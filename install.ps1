# ISyCode — Universal Installer for Windows (PowerShell)
# Usage:
#   irm https://raw.githubusercontent.com/DannyBaanks/ISyCode/main/install.ps1 | iex
#   .\install.ps1 [-Dir <Path>] [-Branch <Name>] [-WithTest] [-Upgrade] [-Uninstall] [-Help]

[CmdletBinding()]
param(
    [string]$Dir = "",
    [string]$Branch = "main",
    [string]$RepoUrl = "https://github.com/DannyBaanks/ISyCode.git",
    [switch]$WithTest,
    [switch]$Upgrade,
    [switch]$Uninstall,
    [switch]$NoModifyPath,
    [switch]$Local,
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-Info([string]$Message) {
    Write-Host "→ " -ForegroundColor Cyan -NoNewline
    Write-Host $Message
}

function Write-Success([string]$Message) {
    Write-Host "✓ " -ForegroundColor Green -NoNewline
    Write-Host $Message
}

function Write-Warn([string]$Message) {
    Write-Host "⚠ " -ForegroundColor Yellow -NoNewline
    Write-Host $Message
}

function Write-Err([string]$Message) {
    Write-Host "✗ " -ForegroundColor Red -NoNewline
    Write-Host $Message
}

if ($Help) {
    Write-Host "ISyCode — Instalador para Windows (PowerShell)" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "Uso:"
    Write-Host "  irm https://raw.githubusercontent.com/DannyBaanks/ISyCode/main/install.ps1 | iex"
    Write-Host "  .\install.ps1 [opciones]"
    Write-Host ""
    Write-Host "Opciones:"
    Write-Host "  -Dir <Ruta>        Directorio de instalación (por defecto: ~\.isycode)"
    Write-Host "  -Local             Usar el checkout local actual como fuente (opt-in explícito)"
    Write-Host "  -Branch <Rama>     Rama de Git a clonar (por defecto: main)"
    Write-Host "  -RepoUrl <Url>     URL del repositorio Git"
    Write-Host "  -WithTest          Instalar dependencias de pruebas ([test])"
    Write-Host "  -Upgrade           Actualizar dependencias si ya está instalado"
    Write-Host "  -NoModifyPath      No sugerir ni modificar la variable PATH del usuario"
    Write-Host "  -Uninstall         Eliminar ISyCode de este equipo"
    Write-Host "  -Help              Mostrar esta ayuda"
    return
}

# Select the current checkout only with -Local.
$detectedRepo = $null
if ($Local) {
    if (Test-Path -LiteralPath ".\pyproject.toml") {
        $content = Get-Content -LiteralPath ".\pyproject.toml" -Raw -ErrorAction SilentlyContinue
        if ($content -match 'name\s*=\s*"isycode"' -and (Test-Path -LiteralPath ".\.git")) {
            $detectedRepo = (Get-Item -LiteralPath ".").FullName
        }
    }
    if (-not $detectedRepo) {
        throw "Se especificó -Local, pero el directorio actual no es un checkout válido de ISyCode."
    }
}

$targetDir = $Dir
if (-not $targetDir) {
    if ($env:ISYCODE_DIR) {
        $targetDir = $env:ISYCODE_DIR
    } elseif ($detectedRepo) {
        $targetDir = $detectedRepo
    } else {
        $targetDir = Join-Path $env:USERPROFILE ".isycode"
    }
}

if ($detectedRepo) {
    if (-not (Test-Path -LiteralPath $targetDir -PathType Container) -or
        (Get-Item -LiteralPath $targetDir).FullName -ne $detectedRepo) {
        throw "-Local requiere que el destino sea el checkout actual."
    }
    $targetDir = $detectedRepo
}

# Uninstall workflow
if ($Uninstall) {
    Write-Info "Desinstalando ISyCode..."
    $venvScripts = Join-Path $targetDir ".venv\Scripts"
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($userPath -like "*$venvScripts*") {
        $newPath = (($userPath -split ';') | Where-Object { $_ -ne $venvScripts -and $_ -ne "" }) -join ';'
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        Write-Success "Se removió $venvScripts del PATH de usuario."
    }
    Write-Success "Desinstalación lista. Si deseas borrar archivos de código y entornos:"
    Write-Host "  Remove-Item -Recurse -Force '$targetDir'"
    return
}

Write-Host "⚡ ISyCode Windows Installer" -ForegroundColor Cyan
Write-Host ""

# 1. Check Git
Write-Info "Comprobando Git..."
$gitCmd = Get-Command "git" -ErrorAction SilentlyContinue
if (-not $gitCmd) {
    Write-Err "Git no se encuentra en el PATH."
    throw "Instala Git for Windows desde https://git-scm.com/ e inténtalo de nuevo."
}
$gitVersion = (& git --version)
Write-Success "Git detectado: $gitVersion"

# 2. Check Python >= 3.10
Write-Info "Comprobando versión de Python (>= 3.10)..."
$pythonCandidates = @("py", "python")
$systemPython = $null

foreach ($cand in $pythonCandidates) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd) {
        $testArgs = if ($cand -eq "py") { @("-3", "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)") } else { @("-c", "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)") }
        & $cand $testArgs
        if ($LASTEXITCODE -eq 0) {
            $systemPython = $cand
            break
        }
    }
}

if (-not $systemPython) {
    Write-Err "Se requiere Python 3.10 o superior y no se encontró en el PATH."
    throw "Descarga e instala Python 3.10+ desde https://www.python.org/downloads/ asegurándote de marcar 'Add Python to PATH'."
}

$pyVerArgs = if ($systemPython -eq "py") { @("-3", "-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')") } else { @("-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')") }
$pyVersion = (& $systemPython $pyVerArgs)
Write-Success "Python $pyVersion detectado ($systemPython)"

function Get-RepositoryIdentity([string]$Url) {
    $hostPattern = '(?<server>[A-Za-z0-9][A-Za-z0-9.-]*)'
    $pathPattern = '(?<repo>[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)'
    if ($Url -cnotmatch "^(?:https://|ssh://git@)$hostPattern/$pathPattern/?\z" -and
        $Url -cnotmatch "^git@${hostPattern}:$pathPattern/?\z") {
        throw "El remoto debe ser una URL HTTPS o SSH de un repositorio."
    }
    $server = $Matches.server.ToLowerInvariant()
    $repo = $Matches.repo -creplace '\.git\z', ''
    if ("/$repo/" -match '/(?:\.{1,2})/|//') {
        throw "La ruta del remoto no es válida."
    }
    if ($server -eq 'github.com') {
        $repo = $repo.ToLowerInvariant()
    }
    return "$server/$repo"
}

# 3. Prepare target directory
$target = Get-Item -LiteralPath $targetDir -Force -ErrorAction SilentlyContinue
if ($target -and ($target.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw "El destino de instalación no puede ser un enlace ni un punto de reanálisis."
}
if (-not $target) {
    Write-Info "Clonando ISyCode en $targetDir (rama: $Branch)..."
    & git clone --depth 1 --no-single-branch -b $Branch -- $RepoUrl $targetDir
    if ($LASTEXITCODE -ne 0) {
        throw "No se pudo clonar el repositorio de ISyCode."
    }
    Write-Success "Repositorio clonado correctamente"
} else {
    $gitRoot = @(& git -C $targetDir rev-parse --show-toplevel 2>$null)
    if ($LASTEXITCODE -ne 0 -or $gitRoot.Count -ne 1 -or
        [IO.Path]::GetFullPath($gitRoot[0]) -ne $target.FullName) {
        throw "El destino existente no es la raíz de un checkout Git."
    }
    & git -C $targetDir rev-parse --verify HEAD 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "El checkout existente no tiene un commit válido."
    }
    $origins = @(& git -C $targetDir config --local --get-all remote.origin.url 2>$null)
    if ($LASTEXITCODE -ne 0 -or $origins.Count -ne 1 -or
        (Get-RepositoryIdentity $origins[0]) -cne (Get-RepositoryIdentity $RepoUrl)) {
        throw "El origen del checkout existente no coincide con el repositorio configurado."
    }
    if ($detectedRepo) {
        Write-Success "Usando repositorio local explícito (-Local): $targetDir"
    } else {
        $checkoutChanges = @(& git --no-optional-locks -C $targetDir -c core.fsmonitor=false status --porcelain --untracked-files=all)
        if ($LASTEXITCODE -ne 0 -or $checkoutChanges.Count -ne 0) {
            throw "El checkout tiene cambios locales o su estado no se pudo verificar. Usa -Local desde el checkout para instalar cambios explícitamente."
        }
        Write-Success "Repositorio existente verificado en $targetDir"
        if ($Upgrade) {
            Write-Info "Actualizando código desde el repositorio configurado..."
            & git -C $targetDir pull --ff-only -- $RepoUrl $Branch
            if ($LASTEXITCODE -ne 0) {
                throw "No se pudo actualizar desde el repositorio configurado."
            }
        }
    }
}

# 4. Setup .venv
$venvDir = Join-Path $targetDir ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$venvIsycode = Join-Path $venvDir "Scripts\isycode.exe"

# .venv es ignorado por Git: un checkout "limpio" puede contener un entorno
# plantado. Verificamos pyvenv.cfg antes de ejecutar su intérprete.
function Test-VenvTrusted {
    param([string]$VenvDir, [string]$CheckoutRoot)
    $config = Join-Path $VenvDir "pyvenv.cfg"
    if (-not (Test-Path -LiteralPath $config)) { return $false }
    $homeValue = (Get-Content -LiteralPath $config | Select-String -Pattern '^home\s*=\s*(.+)$').Matches.Groups[1].Value.Trim()
    if ([string]::IsNullOrWhiteSpace($homeValue)) { return $false }
    try {
        $homeFull = [System.IO.Path]::GetFullPath($homeValue)
        $rootFull = [System.IO.Path]::GetFullPath($CheckoutRoot).TrimEnd('\') + '\'
        if ($homeFull.StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) { return $false }
    } catch { return $false }
    return $true
}

if ((Test-Path -LiteralPath $venvPython) -and -not (Test-VenvTrusted -VenvDir $venvDir -CheckoutRoot $targetDir)) {
    Write-Warning "El entorno virtual existente no parece legítimo; recreándolo..."
    Remove-Item -LiteralPath $venvDir -Recurse -Force
}

Write-Info "Configurando entorno virtual aislado (.venv)..."
if (-not (Test-Path -LiteralPath $venvPython)) {
    $venvCreateArgs = if ($systemPython -eq "py") { @("-3", "-m", "venv", $venvDir) } else { @("-m", "venv", $venvDir) }
    & $systemPython $venvCreateArgs
    if ($LASTEXITCODE -ne 0) {
        throw "No se pudo crear el entorno virtual en $venvDir"
    }
}

$pkgSpec = if ($WithTest) { "$targetDir[test]" } else { $targetDir }
Write-Info "Instalando dependencias de ISyCode (esto puede tardar unos segundos)..."
& $venvPython -m pip install --upgrade --disable-pip-version-check --quiet -e $pkgSpec
if ($LASTEXITCODE -ne 0) {
    throw "Falló la instalación de dependencias con pip."
}
Write-Success "Entorno virtual y dependencias listas"

# 5. Verify installation
Write-Info "Verificando comando isycode..."
if (-not (Test-Path -LiteralPath $venvIsycode)) {
    throw "No se encontró el ejecutable $venvIsycode tras la instalación."
}
$isyVer = (& $venvPython -c "import isycode; print(getattr(isycode, '__version__', '1.0.0'))")
Write-Success "ISyCode v$isyVer listo para usarse"

# 6. Check PATH
$scriptsDir = Join-Path $venvDir "Scripts"
$currentUserPath = [Environment]::GetEnvironmentVariable("Path", "User")
$inPath = ($env:PATH -split ';') -contains $scriptsDir

if (-not $inPath -and -not $NoModifyPath) {
    Write-Warn "$scriptsDir no está actualmente en tu variable PATH."
    Write-Host "  ¿Deseas agregar $scriptsDir a tu variable PATH de usuario automáticamente? (S/n): " -ForegroundColor Yellow -NoNewline
    $answer = Read-Host
    if ($answer -ne "n" -and $answer -ne "N") {
        $updatedPath = if ($currentUserPath) { "$currentUserPath;$scriptsDir" } else { $scriptsDir }
        [Environment]::SetEnvironmentVariable("Path", $updatedPath, "User")
        $env:PATH = "$env:PATH;$scriptsDir"
        Write-Success "Se agregó al PATH de usuario. Los cambios tendrán efecto en tus nuevas terminales."
        $inPath = $true
    } else {
        Write-Host "  Para ejecutar 'isycode' sin la ruta completa, agrega esta carpeta a tu PATH manualmente:"
        Write-Host "    $scriptsDir" -ForegroundColor Cyan
    }
}

# 7. Summary
Write-Host ""
Write-Host "✨ ¡ISyCode se ha instalado correctamente en Windows!" -ForegroundColor Green
Write-Host ""
Write-Host "Para iniciar el agente:"
if ($inPath) {
    Write-Host "  isycode" -ForegroundColor Cyan
} else {
    Write-Host "  & `"$venvIsycode`"" -ForegroundColor Cyan
}
Write-Host ""
Write-Host "Para mantenerlo actualizado en el futuro:"
Write-Host "  isycode actualizar" -ForegroundColor Yellow
Write-Host ""
