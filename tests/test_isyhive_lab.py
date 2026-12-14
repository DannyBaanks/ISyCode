import unittest

from isycode.isyhive_lab import parse_lab_command


class LabCommands(unittest.TestCase):
    def test_allowed(self):
        for cmd in ("link", "status", "unlink"):
            self.assertEqual(parse_lab_command(cmd), ("isyco_" + cmd, {}))
        self.assertEqual(parse_lab_command("accept 123456"), ("isyco_accept", {"code": "123456"}))
        self.assertEqual(parse_lab_command("claim 5"), ("isyco_claim", {"id": 5}))
        self.assertEqual(parse_lab_command("send x two words"), ("isyco_send", {"ref": "x", "title": "two words"}))
        self.assertEqual(parse_lab_command("reply 2 all good"), ("isyco_reply", {"id": 2, "result": "all good"}))

    def test_rejected(self):
        for cmd in ("", "link extra", "claim 0", "accept 123", "reply x title", "send x", "start", "exec"):
            with self.assertRaises(ValueError):
                parse_lab_command(cmd)
