# Installs a released Soarer toolchain on Windows (x86_64):
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/AbdulrahmanZaidan/soarer/master/install.ps1 | iex"
#
# Settings (environment variables):
#   SOARER_VERSION      a release such as 0.3.0 (default: the latest release)
#   SOARER_INSTALL_DIR  where to install (default: %LOCALAPPDATA%\Soarer)
#   SOARER_ARCHIVE      install this downloaded .zip instead of fetching one
#
# The toolchain goes to SOARER_INSTALL_DIR\VERSION, and its bin folder is added to your
# user PATH. Nothing else changes.
$ErrorActionPreference = "Stop"
$Repo = "AbdulrahmanZaidan/soarer"
$Dir = if ($env:SOARER_INSTALL_DIR) { $env:SOARER_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA "Soarer" }
$Arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "x86_64" }
if ($Arch -ne "x86_64") { throw "install: no Windows release for $Arch yet (x86_64 only)" }

$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("soarer-install-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $Tmp | Out-Null
try {
    if ($env:SOARER_ARCHIVE) {
        $Archive = $env:SOARER_ARCHIVE
    } else {
        $Version = $env:SOARER_VERSION
        if (-not $Version) {
            $latest = Invoke-RestMethod "https://api.github.com/repos/$Repo/releases/latest"
            $Version = $latest.tag_name.TrimStart("v")
        }
        $Name = "soarer-$Version-windows-$Arch.zip"
        $Url = "https://github.com/$Repo/releases/download/v$Version/$Name"
        Write-Host "downloading $Name"
        $Archive = Join-Path $Tmp $Name
        Invoke-WebRequest $Url -OutFile $Archive -UseBasicParsing
        Invoke-WebRequest "$Url.sha256" -OutFile "$Archive.sha256" -UseBasicParsing
        $want = ((Get-Content "$Archive.sha256" -Raw).Trim() -split "\s+")[0].ToLower()
        $got = (Get-FileHash $Archive -Algorithm SHA256).Hash.ToLower()
        if ($want -ne $got) { throw "install: checksum mismatch for $Name (expected $want, got $got)" }
    }
    $Unpack = Join-Path $Tmp "unpack"
    Expand-Archive $Archive -DestinationPath $Unpack
    $Top = Get-ChildItem $Unpack | Select-Object -First 1
    if (-not (Test-Path (Join-Path $Top.FullName "bin\soarer.exe"))) { throw "install: the archive has no bin\soarer.exe" }
    $Ver = $Top.Name -replace "^soarer-", "" -replace "-windows-.*$", ""
    $Target = Join-Path $Dir $Ver
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    if (Test-Path $Target) { Remove-Item -Recurse -Force $Target }
    Move-Item $Top.FullName $Target
    $Bin = Join-Path $Target "bin"

    # the user PATH: drop older Soarer folders, add this one
    $UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $Parts = @()
    if ($UserPath) { $Parts = $UserPath -split ";" | Where-Object { $_ -and -not $_.StartsWith($Dir) } }
    $Parts = @($Bin) + $Parts
    [Environment]::SetEnvironmentVariable("Path", ($Parts -join ";"), "User")
    $env:Path = "$Bin;$env:Path"

    Write-Host "installed Soarer $Ver in $Target (added to your user PATH)"
    & (Join-Path $Bin "soarer.exe") --version
    if (-not (Get-Command clang -ErrorAction SilentlyContinue)) {
        Write-Host ""
        Write-Host "Soarer compiles through clang and the Microsoft C libraries, which are not installed:"
        Write-Host "  winget install LLVM.LLVM"
        Write-Host "  winget install Microsoft.VisualStudio.2022.BuildTools   (choose 'Desktop development with C++')"
    }
    Write-Host ""
    Write-Host "Open a new terminal, then try:  soarer new hello; cd hello; soarer run"
} finally {
    Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
}
