"""Session-local images; transport payloads are bound to provider requests."""
import atexit
import base64
from collections.abc import Iterable, Mapping
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

_CAPABILITIES: dict[tuple[str, str], bool] = {}

_MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_SESSION_IMAGE_COUNT = 16
MAX_SESSION_IMAGE_BYTES = 32 * 1024 * 1024
MAX_REQUEST_IMAGE_COUNT = 4
MAX_REQUEST_IMAGE_PAYLOAD_BYTES = 24 * 1024 * 1024
MAX_TURN_IMAGE_REQUESTS = 4
MAX_TURN_IMAGE_PAYLOAD_BYTES = 48 * 1024 * 1024

_IMAGE_LABEL_RE = re.compile(r"\[IMAGE#\d+\]")
_IMAGE_LABEL_CI_RE = re.compile(r"\[IMAGE#(\d+)\]", re.IGNORECASE)
_DATA_IMAGE_URL_RE = re.compile(
    r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/]*={0,2}"
)


class ImageTurnLimitError(ValueError):
    """A valid request would exceed the cumulative image budget for this turn."""


def record_image_capability(provider, model, entry):
    architecture = entry.get("architecture")
    architecture = architecture if isinstance(architecture, dict) else {}
    modalities = entry.get("inputModalities") or entry.get("input_modalities") or architecture.get("input_modalities")
    if isinstance(modalities, list):
        _CAPABILITIES[(provider, model)] = "image" in modalities

def accepts_images(provider, model):
    from isycode.capability_observations import observed
    learned = observed(provider, model, "images")
    return learned if learned is not None else _CAPABILITIES.get((provider, model))


def record_image_result(provider, model, supported):
    from isycode.capability_observations import record
    return record(provider, model, "images", supported)


_IMAGE_RETRY_KINDS = {"IMAGES", "STREAM", "REQUEST", "UNKNOWN", "TIMEOUT"}


def _earlier_image(match: re.Match[str]) -> str:
    return f"(earlier image #{match.group(0)[7:-1]}, not attached here) "


def plain_prompt(text: str) -> str:
    """The words of a turn after its image labels are removed."""
    cleaned = re.sub(r"\[IMAGE#\d+\]", "", text)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned or "I attached an image, but it could not be sent."


def labels_in_text(text: str) -> list[str]:
    """Return unique canonical [IMAGE#n] labels found in text in order."""
    found: list[str] = []
    seen: set[str] = set()
    for match in _IMAGE_LABEL_CI_RE.finditer(str(text or "")):
        label = f"[IMAGE#{match.group(1)}]"
        if label not in seen:
            seen.add(label)
            found.append(label)
    return found


def replace_image_labels_with_paths(text: str, image_paths: Mapping[str, str]) -> str:
    """Replace every [IMAGE#n] label with its exact local file path (never leaking [IMAGE#n])."""
    raw = str(text or "")
    if not raw:
        return ""
    lookup: dict[str, str] = {}
    for key, value in (image_paths or {}).items():
        if not isinstance(key, str) or not isinstance(value, str) or not value.strip():
            continue
        match = _IMAGE_LABEL_CI_RE.fullmatch(key.strip())
        if match:
            lookup[f"[IMAGE#{match.group(1)}]"] = value.strip()

    def _sub(match: re.Match[str]) -> str:
        canonical = f"[IMAGE#{match.group(1)}]"
        resolved = lookup.get(canonical)
        if resolved:
            return resolved
        return "[image unavailable]"

    return _IMAGE_LABEL_CI_RE.sub(_sub, raw)


def labels_in_messages(messages) -> list[str]:
    """Return unique [IMAGE#n] labels referenced by user messages in order."""
    found: list[str] = []
    seen: set[str] = set()
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        texts = []
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    texts.append(str(part.get("text") or ""))
        for chunk in texts:
            for label in re.findall(r"\[IMAGE#\d+\]", chunk):
                if label not in seen:
                    seen.add(label)
                    found.append(label)
    return found


def image_failure_should_continue(exc, *, sent: bool, used: bool, saw_output: bool) -> bool:
    """One text continuation after an image payload dies before any answer.

    Auth, quota, and connection failures are not image failures. A turn that
    already produced text or reasoning is left alone.
    """
    if not sent or used or saw_output:
        return False
    from isycode.provider_errors import classify_provider_error
    return classify_provider_error(exc)["error_kind"] in _IMAGE_RETRY_KINDS


class ImageAttachments:
    def __init__(self):
        self.items = {}
        self.sequence = 0
        self._digests: dict[tuple[str, str], str] = {}
        self._total_bytes = 0
        self._stage_dir: Path | None = None
        self._staged_paths: dict[str, Path] = {}
        self._source_paths: dict[str, Path] = {}

    def capture(self, mime, data, *, source_path: Path | str | None = None):
        signatures = {"image/png": data.startswith(b"\x89PNG\r\n\x1a\n"), "image/jpeg": data.startswith(b"\xff\xd8\xff"), "image/gif": data.startswith((b"GIF87a", b"GIF89a")), "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}
        if not signatures.get(mime) or len(data) > MAX_IMAGE_BYTES:
            raise ValueError("unsupported or invalid image")
        resolved_source: Path | None = None
        if source_path is not None:
            try:
                resolved_source = Path(source_path).expanduser().resolve()
            except OSError:
                resolved_source = Path(source_path).expanduser()
        digest = hashlib.sha256(data).hexdigest()
        existing = self._digests.get((mime, digest))
        if existing is not None and self.items.get(existing) == (mime, data):
            if resolved_source is not None and existing not in self._source_paths:
                self._source_paths[existing] = resolved_source
            return existing
        if (len(self.items) >= MAX_SESSION_IMAGE_COUNT
                or self._total_bytes + len(data) > MAX_SESSION_IMAGE_BYTES):
            raise ValueError("image attachment session limit reached")
        self.sequence += 1
        label = f"[IMAGE#{self.sequence}]"
        retained = bytes(data)
        self.items[label] = (mime, retained)
        self._digests[(mime, digest)] = label
        self._total_bytes += len(retained)
        if resolved_source is not None:
            self._source_paths[label] = resolved_source
        return label

    @staticmethod
    def _payload_size(mime: str, data: bytes) -> int:
        return len(f"data:{mime};base64,") + 4 * ((len(data) + 2) // 3)

    def validate_request(self, messages) -> tuple[int, int]:
        """Reject a multimodal request before it exceeds the outbound image budget."""
        image_count = 0
        payload_bytes = 0
        for message in messages:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if message.get("role") == "user" and isinstance(content, str):
                for label in dict.fromkeys(_IMAGE_LABEL_RE.findall(content)):
                    if label not in self.items:
                        raise ValueError(
                            "Image attachment unavailable; paste it again before sending")
                    mime, data = self.items[label]
                    image_count += 1
                    payload_bytes += self._payload_size(mime, data)
            elif isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict) or part.get("type") != "image_url":
                        continue
                    image_url = part.get("image_url")
                    url = image_url.get("url") if isinstance(image_url, dict) else None
                    if not isinstance(url, str):
                        raise ValueError("invalid image attachment payload")
                    if url.startswith("data:image/"):
                        if _DATA_IMAGE_URL_RE.fullmatch(url) is None:
                            raise ValueError("invalid image attachment payload")
                        image_count += 1
                        payload_bytes += len(url)
            if (image_count > MAX_REQUEST_IMAGE_COUNT
                    or payload_bytes > MAX_REQUEST_IMAGE_PAYLOAD_BYTES):
                raise ValueError("image attachment request limit reached")
        return image_count, payload_bytes

    def account_turn_request(self, messages, *, requests_sent: int,
                             payload_bytes_sent: int) -> tuple[int, int]:
        """Account one provider-bound request against cumulative turn image limits."""
        image_count, payload_bytes = self.validate_request(messages)
        if image_count == 0:
            return requests_sent, payload_bytes_sent
        if (requests_sent >= MAX_TURN_IMAGE_REQUESTS
                or payload_bytes_sent + payload_bytes > MAX_TURN_IMAGE_PAYLOAD_BYTES):
            raise ImageTurnLimitError("image attachment turn limit reached")
        return requests_sent + 1, payload_bytes_sent + payload_bytes

    def stage_for_labels(self, labels) -> list[dict[str, object]]:
        """Write captured image bytes to a session-private 0700/0600 temp dir for FlowSight inspection."""
        staged: list[dict[str, object]] = []
        valid = [label for label in labels if label in self.items]
        if not valid:
            return staged
        if self._stage_dir is None or not self._stage_dir.is_dir():
            tmp = Path(tempfile.mkdtemp(prefix="isycode-img-"))
            if os.name == "posix":
                try:
                    os.chmod(tmp, 0o700)
                except OSError:
                    pass
            self._stage_dir = tmp
            atexit.register(self.cleanup)
        for label in valid:
            mime, data = self.items[label]
            path = self._staged_paths.get(label)
            if path is None or not path.is_file():
                num = re.sub(r"[^0-9]", "", label) or str(len(self._staged_paths) + 1)
                ext = _MIME_EXT.get(mime, ".png")
                path = self._stage_dir / f"image_{num}{ext}"
                path.write_bytes(data)
                if os.name == "posix":
                    try:
                        os.chmod(path, 0o600)
                    except OSError:
                        pass
                self._staged_paths[label] = path
            staged.append({
                "label": label,
                "path": str(path),
                "mime": mime,
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            })
        return staged

    def persist_for_labels(self, labels: Iterable[str], directory: Path) -> dict[str, str]:
        """Resolve each [IMAGE#n] label to a persistent local file path.

        Uses the original disk path when known and present; otherwise atomically
        writes the retained image bytes into ``directory`` (never deleted by
        ``cleanup()``). If the image is no longer in memory (e.g. after restart),
        reuses any existing ``image_<n>.*`` file in ``directory``.
        """
        target_dir = Path(directory)
        resolved: dict[str, str] = {}
        seen: set[str] = set()
        for raw_label in labels:
            match = _IMAGE_LABEL_CI_RE.fullmatch(str(raw_label or "").strip())
            if not match:
                continue
            num = match.group(1)
            label = f"[IMAGE#{num}]"
            if label in seen:
                continue
            seen.add(label)
            source = self._source_paths.get(label)
            if source is not None and source.is_file():
                resolved[label] = str(source)
                continue
            if label in self.items:
                mime, data = self.items[label]
                ext = _MIME_EXT.get(mime, ".png")
                target_dir.mkdir(parents=True, exist_ok=True)
                if os.name == "posix":
                    try:
                        os.chmod(target_dir, 0o700)
                    except OSError:
                        pass
                target = target_dir / f"image_{num}{ext}"
                reused = False
                if target.is_file():
                    try:
                        if target.read_bytes() == data:
                            reused = True
                    except OSError:
                        reused = False
                if not reused:
                    tmp_path = target_dir / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
                    fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    try:
                        with os.fdopen(fd, "wb") as handle:
                            handle.write(data)
                            handle.flush()
                            os.fsync(handle.fileno())
                        os.replace(tmp_path, target)
                    except BaseException:
                        try:
                            tmp_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise
                try:
                    final_path = target.resolve()
                except OSError:
                    final_path = target
                self._source_paths[label] = final_path
                resolved[label] = str(final_path)
                continue
            if target_dir.is_dir():
                for candidate in sorted(target_dir.glob(f"image_{num}.*")):
                    if candidate.is_file() and not candidate.name.startswith(".") and candidate.suffix != ".tmp":
                        try:
                            final_path = candidate.resolve()
                        except OSError:
                            final_path = candidate
                        self._source_paths[label] = final_path
                        resolved[label] = str(final_path)
                        break
        return resolved

    def image_metadata_for_labels(
        self,
        labels: Iterable[str],
        *,
        directory: Path | None = None,
    ) -> list[dict[str, object]]:
        """Return local-file metadata for ``labels``, preferring persistent session paths."""
        ordered: list[str] = []
        seen: set[str] = set()
        for raw_label in labels:
            match = _IMAGE_LABEL_CI_RE.fullmatch(str(raw_label or "").strip())
            if not match:
                continue
            canonical = f"[IMAGE#{match.group(1)}]"
            if canonical not in seen:
                seen.add(canonical)
                ordered.append(canonical)
        if not ordered:
            return []
        persisted: dict[str, str] = {}
        if directory is not None:
            try:
                persisted = self.persist_for_labels(ordered, directory)
            except OSError:
                persisted = {}
        missing = [label for label in ordered if label not in persisted and label in self.items]
        staged_by_label: dict[str, dict[str, object]] = {}
        if missing:
            for item in self.stage_for_labels(missing):
                staged_by_label[str(item.get("label") or "")] = item
        records: list[dict[str, object]] = []
        for label in ordered:
            path_str = persisted.get(label)
            if path_str:
                if label in self.items:
                    mime, data = self.items[label]
                    records.append({
                        "label": label,
                        "path": path_str,
                        "mime": mime,
                        "size_bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    })
                else:
                    p = Path(path_str)
                    if p.is_file():
                        try:
                            data = p.read_bytes()
                        except OSError:
                            data = b""
                        ext = p.suffix.lower()
                        mime = next((m for m, e in _MIME_EXT.items() if e == ext), "image/png")
                        records.append({
                            "label": label,
                            "path": path_str,
                            "mime": mime,
                            "size_bytes": len(data),
                            "sha256": hashlib.sha256(data).hexdigest() if data else "",
                        })
            elif label in staged_by_label:
                records.append(staged_by_label[label])
        return records

    def cleanup(self) -> None:
        """Release retained images and remove session-private staged files."""
        stage_dir = self._stage_dir
        self._stage_dir = None
        self._staged_paths.clear()
        self._source_paths.clear()
        self.items.clear()
        self._digests.clear()
        self._total_bytes = 0
        if stage_dir is not None and stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)

    def content_for_label(self, label: str, caption: str, *, messages=None):
        """Build a multimodal content list for one captured label without parsing ``caption``."""
        if label not in self.items:
            raise ValueError("Image attachment unavailable; paste it again before sending")
        request = list(messages or ())
        request.append({"role": "user", "content": label})
        self.validate_request(request)
        mime, data = self.items[label]
        return [
            {"type": "text", "text": caption},
            {"type": "image_url", "image_url": {"url": "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")}},
        ]

    def content(self, text):
        labels = list(dict.fromkeys(re.findall(r"\[IMAGE#\d+\]", text)))
        if not labels:
            return text
        self.validate_request([{"role": "user", "content": text}])
        content = [{"type": "text", "text": text}]
        for label in labels:
            mime, data = self.items[label]
            content.append({"type": "text", "text": label})
            content.append({"type": "image_url", "image_url": {"url": "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")}})
        return content

    def without_images(self, messages, *, blind_guidance: str | None = None):
        """Copy of the turn with image payloads removed and the question kept."""
        result = []
        last_img_idx: int | None = None
        for idx, message in enumerate(messages):
            copied = dict(message)
            text = copied.get("content")
            if copied.get("role") == "user" and isinstance(text, str) and re.search(r"\[IMAGE#\d+\]", text):
                copied["content"] = plain_prompt(text)
                last_img_idx = idx
            elif copied.get("role") == "user" and isinstance(text, list):
                words = [str(part.get("text") or "") for part in text
                         if isinstance(part, dict) and part.get("type") == "text"]
                copied["content"] = plain_prompt("\n".join(words))
                last_img_idx = idx
            result.append(copied)
        if blind_guidance and last_img_idx is not None:
            result[last_img_idx]["content"] = (
                f"{result[last_img_idx]['content']}\n\n{blind_guidance.strip()}"
            )
        return result

    @staticmethod
    def delivered_as_text(messages):
        """Retire accepted payloads in the next request, leaving the original turn intact."""
        result = []
        for message in messages:
            parts = message.get("content")
            if (message.get("role") == "user" and isinstance(parts, list)
                    and any(isinstance(p, dict) and p.get("type") == "image_url" for p in parts)):
                words = [str(p.get("text") or "") for p in parts
                         if isinstance(p, dict) and p.get("type") == "text"]
                # content() adds a copy of each label immediately before its image.
                # Tool images instead have just a caption.
                text = "\n".join(w for i, w in enumerate(words)
                                 if not (i and _IMAGE_LABEL_RE.fullmatch(w) and w in words[0]))
                if _IMAGE_LABEL_RE.search(text):
                    text = _IMAGE_LABEL_RE.sub(_earlier_image, text)
                else:
                    text = f"{text} (earlier image, not attached here)".strip()
                message = {**message, "content": text}
            result.append(message)
        return result

    def reserve_labels(self, messages) -> None:
        """Advance sequence past [IMAGE#n] labels already present in a reopened transcript."""
        for label in labels_in_messages(messages):
            digits = label[7:-1]
            if digits.isdigit():
                num = int(digits)
                if num > self.sequence:
                    self.sequence = num

    def strip_unavailable_history(
        self,
        messages,
        *,
        keep_from: int | None = None,
        model_accepts_images: bool | None = None,
    ) -> list[dict]:
        """Keep earlier attachments as references, even while their bytes are cached.

        Messages at or after ``keep_from`` (default: the last user turn) are left
        untouched so missing attachments in the active prompt still fail closed.
        """
        if keep_from is None:
            keep_from = max(
                (i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "user"),
                default=len(messages),
            )
        result = []
        for idx, message in enumerate(messages):
            copied = dict(message) if isinstance(message, dict) else message
            if (idx < keep_from
                    and isinstance(copied, dict)
                    and copied.get("role") == "user"
                    and isinstance(copied.get("content"), str)
                    and _IMAGE_LABEL_RE.search(copied["content"])):
                def _replace(match: re.Match[str]) -> str:
                    label = match.group(0)
                    if model_accepts_images is not False and label in self.items:
                        return _earlier_image(match)
                    num = label[7:-1]
                    return f"(earlier image #{num} unavailable) "
                copied["content"] = _IMAGE_LABEL_RE.sub(_replace, copied["content"])
            result.append(copied)
        return result

    def prepare(self, messages, provider, model, *, image_guidance: str | None = None):
        self.validate_request(messages)
        result = []
        last_img_idx: int | None = None
        for idx, message in enumerate(messages):
            copied = dict(message)
            text = copied.get("content")
            if copied.get("role") == "user" and isinstance(text, str) and re.search(r"\[IMAGE#\d+\]", text):
                if accepts_images(provider, model) is False:
                    raise ValueError("This provider/model reports no image support; choose another model or remove the image")
                copied["content"] = self.content(text)
                last_img_idx = idx
            result.append(copied)
        if image_guidance and last_img_idx is not None and isinstance(result[last_img_idx].get("content"), list):
            result[last_img_idx]["content"] = [
                *result[last_img_idx]["content"],
                {"type": "text", "text": image_guidance.strip()},
            ]
        return result
