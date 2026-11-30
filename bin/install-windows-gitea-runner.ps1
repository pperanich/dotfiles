#Requires -RunAsAdministrator
<#
Install and configure an isolated Windows Gitea Actions runner service (GiteaRunner)
on pp-wd1 under a dedicated non-admin local account (.\gitea-runner) wrapped by NSSM.

Features:
  1. Optional machine-wide toolchain install via winget (-InstallToolchains).
  2. Creates dedicated non-admin local account .\gitea-runner with SeServiceLogonRight.
  3. Locks down C:\gitea-runner with exclusive NTFS ACLs (isolated from personal profiles).
  4. Downloads gitea-runner.exe and verifies SHA-256 against upstream checksums.txt.
  5. Writes C:\gitea-runner\config.yaml with absolute paths, host labels, and local sccache.
  6. Registers against Gitea using a secure prompt or clipboard (-FromClipboard); token never
     touches command-line history and is deleted immediately after registration.
  7. Installs/updates an auto-start NSSM Windows Service with 10 MiB log rotation.

Run once in an elevated PowerShell:
  powershell -ExecutionPolicy Bypass -File .\bin\install-windows-gitea-runner.ps1 -InstallToolchains

Re-run to upgrade RunnerVersion or update config/labels without re-registering (unless labels
changed or -ForceRegister is passed).
#>
param(
  [string]$GiteaUrl = "https://gitea.prestonperanich.com",
  [string]$RunnerName = $env:COMPUTERNAME.ToLowerInvariant(),
  [string]$RunnerVersion = "6.0.0",
  [string[]]$Labels = @("windows-x64:host", "windows-latest:host"),
  [ValidateRange(1, 16)]
  [int]$Capacity = 1,
  [string]$InstallDir = "C:\gitea-runner",
  [string]$ServiceName = "GiteaRunner",
  [string]$RunnerUser = "gitea-runner",
  [switch]$InstallToolchains,
  [switch]$FromClipboard,
  [switch]$ForceRegister
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Write-Step([string]$Message) {
  Write-Host "==> $Message" -ForegroundColor Cyan
}

function New-RandomPassword([int]$Length = 32) {
  $chars = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#+=_-"
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try {
    while ($true) {
      $bytes = New-Object byte[] $Length
      $rng.GetBytes($bytes)
      $sb = [System.Text.StringBuilder]::new($Length)
      foreach ($b in $bytes) {
        [void]$sb.Append($chars[$b % $chars.Length])
      }
      $pw = $sb.ToString()
      if ($pw -cmatch '[a-z]' -and $pw -cmatch '[A-Z]' -and $pw -match '[0-9]' -and $pw -match '[!@#+=_-]') {
        return $pw
      }
    }
  } finally {
    $rng.Dispose()
  }
}

function Find-Nssm {
  $candidates = @()
  $wingetPkg = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages") -Filter "nssm.exe" -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match "win64" } | Select-Object -First 1
  if ($wingetPkg) { $candidates += $wingetPkg.FullName }
  $candidates += @(
    (Join-Path $env:ProgramFiles "NSSM\win64\nssm.exe"),
    (Join-Path $env:ProgramFiles "nssm\nssm.exe"),
    "C:\ProgramData\chocolatey\bin\nssm.exe"
  )
  $cmd = Get-Command nssm.exe -ErrorAction SilentlyContinue
  if ($cmd) { $candidates += $cmd.Source }
  foreach ($path in $candidates) {
    if ($path -and (Test-Path $path)) { return $path }
  }
  return $null
}

function Copy-ToolBinary([string]$ExeName, [string]$DestDir) {
  $src = $null
  $pkg = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages") -Filter $ExeName -Recurse -ErrorAction SilentlyContinue |
    Select-Object -First 1
  if ($pkg) { $src = $pkg.FullName }
  if (-not $src) {
    $cmd = Get-Command $ExeName -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source)) {
      $src = $cmd.Source
    }
  }
  if (-not $src) { return }
  # Only stage user-profile binaries; machine-wide Program Files installs are already readable.
  if ($src -like "$env:USERPROFILE*") {
    $dest = Join-Path $DestDir $ExeName
    if (Test-Path $dest) {
      $srcHash = (Get-FileHash -Path $src -Algorithm SHA256).Hash
      $dstHash = (Get-FileHash -Path $dest -Algorithm SHA256).Hash
      if ($srcHash -eq $dstHash) { return }
    }
    Copy-Item -Path $src -Destination $dest -Force
    Write-Host "  Staged $ExeName into $dest"
  }
}

function Set-RunnerDirectoryAcl([string]$Path, [string]$AccountName) {
  # Apply (OI)(CI) only to the root folder; reset children so files inherit cleanly instead of getting empty DACLs.
  & icacls $Path /inheritance:r /grant:r "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" "$env:COMPUTERNAME\${AccountName}:(OI)(CI)F" | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "icacls on $Path failed with exit code $LASTEXITCODE" }
  if (Get-ChildItem -Path $Path -Force -ErrorAction SilentlyContinue) {
    & icacls "$Path\*" /reset /T /C | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls /reset on $Path failed with exit code $LASTEXITCODE" }
  }
}

function Install-WingetPackage([string]$Id, [string]$OverrideArgs = "") {
  Write-Host "  Installing $Id..."
  $args = @(
    "install", "--id", $Id, "--exact", "--silent",
    "--accept-package-agreements", "--accept-source-agreements",
    "--disable-interactivity"
  )
  if ($OverrideArgs) {
    $args += @("--override", $OverrideArgs)
  }
  & winget @args
  # 0 = installed, -1978335189 = already installed / no applicable upgrade.
  if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1978335189) {
    throw "winget install $Id failed with exit code $LASTEXITCODE"
  }
}

function Grant-LogonAsService([string]$AccountName) {
  $ntAccount = New-Object System.Security.Principal.NTAccount($env:COMPUTERNAME, $AccountName)
  $sid = $ntAccount.Translate([System.Security.Principal.SecurityIdentifier]).Value
  $tmpInf = Join-Path $env:TEMP "gitea-runner-secpol.inf"
  $tmpDb = Join-Path $env:TEMP "gitea-runner-secpol.sdb"
  try {
    & secedit /export /cfg $tmpInf /areas USER_RIGHTS | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "secedit /export failed ($LASTEXITCODE)" }
    $lines = Get-Content -Path $tmpInf -Encoding Unicode
    $updated = $false
    $out = [System.Collections.Generic.List[string]]::new()
    foreach ($line in $lines) {
      if ($line -match '^SeServiceLogonRight\s*=\s*(.*)$') {
        $existing = $Matches[1].Trim()
        if ($existing -notmatch [regex]::Escape("*$sid")) {
          $newVal = if ($existing) { "$existing,*$sid" } else { "*$sid" }
          $out.Add("SeServiceLogonRight = $newVal")
        } else {
          $out.Add($line)
        }
        $updated = $true
      } else {
        $out.Add($line)
      }
    }
    if (-not $updated) {
      $insertIdx = $out.IndexOf("[Privilege Rights]")
      if ($insertIdx -ge 0) {
        $out.Insert($insertIdx + 1, "SeServiceLogonRight = *$sid")
      } else {
        $out.Add("[Privilege Rights]")
        $out.Add("SeServiceLogonRight = *$sid")
      }
    }
    Set-Content -Path $tmpInf -Value $out -Encoding Unicode
    & secedit /configure /db $tmpDb /cfg $tmpInf /areas USER_RIGHTS | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "secedit /configure failed ($LASTEXITCODE)" }
  } finally {
    Remove-Item -Path $tmpInf, $tmpDb -Force -ErrorAction SilentlyContinue
  }
}

function Read-RegistrationToken {
  if ($FromClipboard) {
    $raw = Get-Clipboard -Raw
    $token = if ($null -ne $raw) { $raw.Trim() } else { "" }
    if (-not $token) { throw "Clipboard is empty; copy the Gitea runner registration token first." }
  } else {
    $sec = Read-Host -Prompt "Enter Gitea runner registration token" -AsSecureString
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try {
      $token = [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim()
    } finally {
      [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    if (-not $token) { throw "Registration token cannot be empty." }
  }
  if ($token -notmatch '^[A-Za-z0-9_-]{32,128}$') {
    throw "Registration token looks invalid (length $($token.Length)); copy the raw 40-character token from Gitea and retry."
  }
  return $token
}

# 1. Optional machine-wide toolchains
if ($InstallToolchains) {
  Write-Step "Installing machine-wide CI toolchains via winget"
  if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    throw "winget is required for -InstallToolchains."
  }
  Install-WingetPackage "NSSM.NSSM"
  Install-WingetPackage "Git.Git"
  Install-WingetPackage "Microsoft.PowerShell"
  Install-WingetPackage "OpenJS.NodeJS.LTS"
  Install-WingetPackage "Rustlang.Rustup"
  Install-WingetPackage "Oven-sh.Bun"
  Install-WingetPackage "Mozilla.sccache"
  Install-WingetPackage "Microsoft.VisualStudio.2022.BuildTools" `
    "--quiet --wait --norestart --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"

  # Refresh PATH for newly installed tools in this session.
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
  if (Get-Command git.exe -ErrorAction SilentlyContinue) {
    & git config --system core.autocrlf false
    & git config --system core.longpaths true
  }
}

# 2. Ensure NSSM is available
Write-Step "Locating NSSM service wrapper"
$nssmPath = Find-Nssm
if (-not $nssmPath) {
  if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    throw "nssm.exe not found and winget is unavailable. Install NSSM or re-run with -InstallToolchains."
  }
  Install-WingetPackage "NSSM.NSSM"
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
  $nssmPath = Find-Nssm
}
if (-not $nssmPath) {
  throw "nssm.exe could not be located after installation."
}
Write-Host "  Using NSSM: $nssmPath"

# 3. Dedicated non-admin local user (defer password rotation for existing accounts until Step 8)
Write-Step "Provisioning isolated local account .\$RunnerUser"
$passwordPlain = $null
$existingUser = Get-LocalUser -Name $RunnerUser -ErrorAction SilentlyContinue
if (-not $existingUser) {
  $passwordPlain = New-RandomPassword 32
  $passwordSecure = ConvertTo-SecureString $passwordPlain -AsPlainText -Force
  New-LocalUser -Name $RunnerUser -Password $passwordSecure `
    -FullName "Gitea Actions Runner" `
    -Description "Isolated Gitea Actions runner service account" `
    -PasswordNeverExpires -UserMayNotChangePassword | Out-Null
  Write-Host "  Created local user .\$RunnerUser"
} else {
  Write-Host "  Using existing local user .\$RunnerUser"
}

$adminMembers = Get-LocalGroupMember -Group "Administrators" -ErrorAction SilentlyContinue |
  Where-Object { $_.Name -eq "$env:COMPUTERNAME\$RunnerUser" }
if ($adminMembers) {
  Remove-LocalGroupMember -Group "Administrators" -Member $RunnerUser
  Write-Host "  Removed .\$RunnerUser from Administrators"
}
Grant-LogonAsService -AccountName $RunnerUser

# 4. Directory layout, NSSM staging & exclusive NTFS ACLs
Write-Step "Creating $InstallDir and locking down NTFS permissions"
$toolchainBinDir = Join-Path $InstallDir "toolchains\bin"
$rustupHome = Join-Path $InstallDir "toolchains\rustup"
$cargoHome = Join-Path $InstallDir "toolchains\cargo"
$dirs = @(
  $InstallDir,
  (Join-Path $InstallDir "work"),
  (Join-Path $InstallDir "cache"),
  (Join-Path $InstallDir "cache\actcache"),
  (Join-Path $InstallDir "cache\sccache"),
  (Join-Path $InstallDir "logs"),
  (Join-Path $InstallDir "toolchains"),
  $toolchainBinDir,
  $rustupHome,
  $cargoHome
)
foreach ($d in $dirs) {
  New-Item -ItemType Directory -Path $d -Force | Out-Null
}
Set-RunnerDirectoryAcl -Path $InstallDir -AccountName $RunnerUser

# Stage nssm.exe inside $InstallDir so SCM never depends on an admin user's profile directory.
$nssmExe = Join-Path $InstallDir "nssm.exe"
$existingSvc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
$needsNssmCopy = -not (Test-Path $nssmExe)
if (-not $needsNssmCopy) {
  $srcHash = (Get-FileHash -Path $nssmPath -Algorithm SHA256).Hash
  $dstHash = (Get-FileHash -Path $nssmExe -Algorithm SHA256).Hash
  $needsNssmCopy = ($srcHash -ne $dstHash)
}
if ($needsNssmCopy) {
  if ($existingSvc -and $existingSvc.Status -eq "Running") {
    Write-Host "  Stopping $ServiceName before updating nssm.exe..."
    Stop-Service -Name $ServiceName -Force
  }
  Copy-Item -Path $nssmPath -Destination $nssmExe -Force
  Write-Host "  Staged NSSM to $nssmExe"
}

# Stage portable user-profile tools and runner-private rustup so .\gitea-runner can execute them.
Copy-ToolBinary -ExeName "bun.exe" -DestDir $toolchainBinDir
Copy-ToolBinary -ExeName "sccache.exe" -DestDir $toolchainBinDir
$runnerRustupExe = Join-Path $cargoHome "bin\rustup.exe"
if (-not (Test-Path $runnerRustupExe)) {
  $rustupInitPath = $null
  $pkgInit = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages") -Filter "rustup-init.exe" -Recurse -ErrorAction SilentlyContinue |
    Select-Object -First 1
  if ($pkgInit) { $rustupInitPath = $pkgInit.FullName }
  if (-not $rustupInitPath) {
    $rustupInit = Get-Command rustup-init.exe -ErrorAction SilentlyContinue
    if ($rustupInit) { $rustupInitPath = $rustupInit.Source }
  }
  $hostRustup = Get-Command rustup.exe -ErrorAction SilentlyContinue
  $hasProfileRustup = $hostRustup -and ($hostRustup.Source -like "$env:USERPROFILE*")
  if ($InstallToolchains -or $rustupInitPath -or $hasProfileRustup) {
    Write-Step "Initializing runner-private Rust toolchain in $InstallDir\toolchains"
    $downloadedInitDir = $null
    if (-not $rustupInitPath) {
      # rustup-init dispatches on argv[0], so the executable filename must be rustup-init.exe.
      $downloadedInitDir = Join-Path $env:TEMP ("gitea-runner-rustup-" + [guid]::NewGuid().ToString("N"))
      New-Item -ItemType Directory -Path $downloadedInitDir -Force | Out-Null
      $rustupInitPath = Join-Path $downloadedInitDir "rustup-init.exe"
      Invoke-WebRequest -Uri "https://win.rustup.rs/x86_64" -OutFile $rustupInitPath -UseBasicParsing
    }
    $prevRustup = $env:RUSTUP_HOME
    $prevCargo = $env:CARGO_HOME
    try {
      $env:RUSTUP_HOME = $rustupHome
      $env:CARGO_HOME = $cargoHome
      & $rustupInitPath -y --no-modify-path --default-toolchain stable
      if ($LASTEXITCODE -ne 0) { throw "rustup-init failed with exit code $LASTEXITCODE" }
    } finally {
      $env:RUSTUP_HOME = $prevRustup
      $env:CARGO_HOME = $prevCargo
      if ($downloadedInitDir) { Remove-Item -Path $downloadedInitDir -Recurse -Force -ErrorAction SilentlyContinue }
    }
  }
}

Set-RunnerDirectoryAcl -Path $InstallDir -AccountName $RunnerUser

# 5. Download and SHA-256 verify gitea-runner.exe
Write-Step "Installing gitea-runner v$RunnerVersion"
$assetName = "gitea-runner-$RunnerVersion-windows-amd64.exe"
$baseReleaseUrl = "https://gitea.com/gitea/runner/releases/download/v$RunnerVersion"
$checksumsContent = (Invoke-WebRequest -Uri "$baseReleaseUrl/checksums.txt" -UseBasicParsing).Content
$checksumsText = if ($checksumsContent -is [byte[]]) {
  [System.Text.Encoding]::UTF8.GetString($checksumsContent)
} else {
  [string]$checksumsContent
}
$checksumLine = ($checksumsText -split "`r?`n") | Where-Object { $_ -match "\s+$([regex]::Escape($assetName))$" } | Select-Object -First 1
if (-not $checksumLine) {
  throw "Could not find SHA-256 entry for $assetName in checksums.txt"
}
$expectedHash = ($checksumLine -split '\s+')[0].ToLowerInvariant()
$runnerExe = Join-Path $InstallDir "gitea-runner.exe"

$needsDownload = $true
if (Test-Path $runnerExe) {
  $currentHash = (Get-FileHash -Path $runnerExe -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($currentHash -eq $expectedHash) {
    $needsDownload = $false
    Write-Host "  gitea-runner.exe already matches v$RunnerVersion ($expectedHash)"
  }
}

$existingSvc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($needsDownload) {
  if ($existingSvc -and $existingSvc.Status -eq "Running") {
    Write-Host "  Stopping $ServiceName before binary update..."
    Stop-Service -Name $ServiceName -Force
  }
  $tmpExe = Join-Path $InstallDir "gitea-runner.exe.download"
  try {
    Invoke-WebRequest -Uri "$baseReleaseUrl/$assetName" -OutFile $tmpExe -UseBasicParsing
    $actualHash = (Get-FileHash -Path $tmpExe -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -ne $expectedHash) {
      throw "SHA-256 mismatch for ${assetName}: expected $expectedHash, got $actualHash"
    }
    Move-Item -Path $tmpExe -Destination $runnerExe -Force
    Write-Host "  Verified and installed $runnerExe ($actualHash)"
  } finally {
    Remove-Item -Path $tmpExe -Force -ErrorAction SilentlyContinue
  }
}

# 6. Write declarative config.yaml
Write-Step "Writing $InstallDir\config.yaml"
$configPath = Join-Path $InstallDir "config.yaml"
$runnerFile = Join-Path $InstallDir ".runner"
$workDir = Join-Path $InstallDir "work"
$actCacheDir = Join-Path $InstallDir "cache\actcache"
$sccacheDir = Join-Path $InstallDir "cache\sccache"

$labelYaml = ($Labels | ForEach-Object { "    - `"$_`"" }) -join "`n"
$yamlEscape = { param([string]$s) $s.Replace("\", "\\") }
$configContent = @"
log:
  level: info

runner:
  file: "$(& $yamlEscape $runnerFile)"
  capacity: $Capacity
  envs:
    CARGO_BUILD_JOBS: "6"
    RUST_MIN_STACK: "16777216"
    RUSTUP_HOME: "$(& $yamlEscape $rustupHome)"
    CARGO_HOME: "$(& $yamlEscape $cargoHome)"
    SCCACHE_DIR: "$(& $yamlEscape $sccacheDir)"
    SCCACHE_CACHE_SIZE: "20G"
  labels:
$labelYaml

cache:
  enabled: true
  dir: "$(& $yamlEscape $actCacheDir)"
  v2: true

host:
  workdir_parent: "$(& $yamlEscape $workDir)"
"@
Set-Content -Path $configPath -Value $configContent -Encoding ascii

# 7. Register runner if needed
$labelsFile = Join-Path $InstallDir ".labels"
$labelsSorted = (($Labels | Sort-Object) -join "`n")
$rawLabels = if (Test-Path $labelsFile) { Get-Content -Path $labelsFile -Raw } else { $null }
$currentLabels = if ($null -ne $rawLabels) { $rawLabels.Trim() } else { "" }

if ($ForceRegister -or -not (Test-Path $runnerFile) -or ($currentLabels -ne $labelsSorted)) {
  Write-Step "Registering runner '$RunnerName' with $GiteaUrl"
  $token = Read-RegistrationToken
  $tmpToken = Join-Path $InstallDir ".reg-token.tmp"
  try {
    Set-Content -Path $tmpToken -Value $token -NoNewline -Encoding ascii
    & icacls $tmpToken /inheritance:r /grant:r "SYSTEM:F" "Administrators:F" | Out-Null
    Remove-Item -Path $runnerFile -Force -ErrorAction SilentlyContinue
    Push-Location $InstallDir
    try {
      & $runnerExe register --no-interactive `
        --instance $GiteaUrl `
        --token-file $tmpToken `
        --name $RunnerName `
        --config $configPath
      if ($LASTEXITCODE -ne 0) {
        throw "gitea-runner register failed with exit code $LASTEXITCODE"
      }
    } finally {
      Pop-Location
    }
    Set-Content -Path $labelsFile -Value $labelsSorted -NoNewline -Encoding ascii
  } finally {
    Remove-Item -Path $tmpToken -Force -ErrorAction SilentlyContinue
  }
} else {
  Write-Step "Runner already registered with matching labels; skipping registration"
}

# Ensure .\gitea-runner owns all created config/registration files.
Set-RunnerDirectoryAcl -Path $InstallDir -AccountName $RunnerUser

# 8. Install or update NSSM Windows Service
Write-Step "Configuring NSSM service '$ServiceName'"
$stdoutLog = Join-Path $InstallDir "logs\runner.stdout.log"
$stderrLog = Join-Path $InstallDir "logs\runner.stderr.log"

$existingSvc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if (-not $existingSvc) {
  & $nssmExe install $ServiceName $runnerExe "daemon" "--config" $configPath
  if ($LASTEXITCODE -ne 0) { throw "nssm install failed ($LASTEXITCODE)" }
} else {
  if ($existingSvc.Status -eq "Running") {
    Stop-Service -Name $ServiceName -Force
  }
  $svcInfo = Get-CimInstance Win32_Service -Filter "Name='$ServiceName'" -ErrorAction SilentlyContinue
  if ($svcInfo -and $svcInfo.PathName -ne "`"$nssmExe`"" -and $svcInfo.PathName -ne $nssmExe) {
    & sc.exe config $ServiceName binPath= "`"$nssmExe`"" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "sc.exe config binPath failed ($LASTEXITCODE)" }
  }
  & $nssmExe set $ServiceName Application $runnerExe | Out-Null
  & $nssmExe set $ServiceName AppParameters "daemon --config `"$configPath`"" | Out-Null
}

& $nssmExe set $ServiceName DisplayName "Gitea Actions Runner ($RunnerName)" | Out-Null
& $nssmExe set $ServiceName Description "Isolated Gitea Actions host runner for $GiteaUrl" | Out-Null
& $nssmExe set $ServiceName AppDirectory $InstallDir | Out-Null
if (-not $passwordPlain) {
  $passwordPlain = New-RandomPassword 32
  $passwordSecure = ConvertTo-SecureString $passwordPlain -AsPlainText -Force
  Set-LocalUser -Name $RunnerUser -Password $passwordSecure `
    -PasswordNeverExpires $true -UserMayChangePassword $false
  Write-Host "  Rotated service password for .\$RunnerUser"
}
& $nssmExe set $ServiceName ObjectName ".\$RunnerUser" $passwordPlain | Out-Null
if ($LASTEXITCODE -ne 0) { throw "nssm set ObjectName failed ($LASTEXITCODE)" }
& $nssmExe set $ServiceName Start SERVICE_AUTO_START | Out-Null
& $nssmExe set $ServiceName AppStdout $stdoutLog | Out-Null
& $nssmExe set $ServiceName AppStderr $stderrLog | Out-Null
& $nssmExe set $ServiceName AppRotateFiles 1 | Out-Null
& $nssmExe set $ServiceName AppRotateOnline 1 | Out-Null
& $nssmExe set $ServiceName AppRotateBytes 10485760 | Out-Null
& $nssmExe set $ServiceName AppRestartDelay 5000 | Out-Null

# Expose runner-local toolchains and Git Bash to jobs without polluting Machine PATH.
$machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
$extraPaths = @(
  $toolchainBinDir,
  (Join-Path $cargoHome "bin"),
  (Join-Path $env:ProgramFiles "Git\bin"),
  (Join-Path $env:ProgramFiles "Git\usr\bin")
) | Where-Object { $_ -and ($machinePath -notlike "*$_*") }
$servicePath = (($extraPaths + @($machinePath)) -join ";").Trim(";")
& $nssmExe set $ServiceName AppEnvironmentExtra "PATH=$servicePath" | Out-Null

# Clear plaintext password variable from memory as soon as NSSM configures SCM.
$passwordPlain = $null

Write-Step "Starting $ServiceName"
Start-Service -Name $ServiceName
Start-Sleep -Seconds 2
$svc = Get-Service -Name $ServiceName
Write-Host "Service '$ServiceName' status: $($svc.Status)" -ForegroundColor Green
if ($svc.Status -ne "Running") {
  throw "Service '$ServiceName' failed to reach Running state; inspect $stderrLog"
}

Write-Host ""
Write-Host "Done. Verify in Gitea -> Actions -> Runners that '$RunnerName' is Online with:"
Write-Host "  $($Labels -join ', ')"
Write-Host "Logs: $stdoutLog and $stderrLog"
