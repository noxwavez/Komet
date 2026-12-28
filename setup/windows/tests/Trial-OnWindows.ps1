# What stand-ins cannot show: the script in Windows PowerShell 5.1 with Windows' own storage commands, on a virtual disk
# made for it. Only for the throwaway Windows computer of GitHub Actions; it refuses to run anywhere else.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') { throw 'Only for a throwaway computer of GitHub Actions.' }
$script = Join-Path (Split-Path -Parent (Split-Path -Parent $PSCommandPath)) '1-Prepare-Windows.ps1'
$ps = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$bad = 0
function Test-That([string]$What, [bool]$Ok) { Write-Host ("{0}  {1}" -f $(if ($Ok) { 'ok    ' } else { 'FAILED' }), $What); if (-not $Ok) { $script:bad++ } }

Write-Host "Windows PowerShell $($PSVersionTable.PSVersion)"
$seen = & $ps -NoProfile -ExecutionPolicy Bypass -File $script -CheckOnly 2>&1 | Out-String
Write-Host $seen
Test-That '-CheckOnly ends without an error on real Windows' ($LASTEXITCODE -eq 0)
Test-That '-CheckOnly reads the memory, the disk and the start type' ($seen -match 'Memory\s+\d+ GB' -and $seen -match 'Disk\s+\d+ GB' -and $seen -match 'Start type\s+(UEFI|old BIOS)')
Test-That '-CheckOnly reaches CachyOS'' server' ($seen -match 'server answers')
Test-That 'nothing the script asks Windows ends in "could not be read" but what a computer in a data centre does not have' (@($seen -split "`n" | Where-Object { $_ -match 'could not be read' -and $_ -notmatch 'BitLocker|Secure Boot|Hibernation|Mains power' }).Count -eq 0)

. $script
$file = Join-Path $env:RUNNER_TEMP 'trial.vhdx'
$make = Join-Path $env:RUNNER_TEMP 'make.txt'
Set-Content $make "create vdisk file=""$file"" maximum=8192 type=expandable`r`nselect vdisk file=""$file""`r`nattach vdisk" -Encoding ASCII
& "$env:SystemRoot\System32\diskpart.exe" /s $make | Out-Null
$disk = @(Get-Disk | Where-Object { $_.Location -eq $file })
if ($disk.Count -ne 1) { throw 'the virtual disk is not there' }
$n = $disk[0].Number
Initialize-Disk -Number $n -PartitionStyle GPT
$part = New-Partition -DiskNumber $n -UseMaximumSize -AssignDriveLetter
$letter = [string]$part.DriveLetter
Format-Volume -DriveLetter $letter -FileSystem NTFS -Confirm:$false | Out-Null
Set-Content "${letter}:\kept.txt" 'still here'

# The script's own step for free space, on the virtual disk instead of C:
$script:MinimumGB = 2; $script:KeepFreeGB = 1; $script:SuggestedGB = 4
$script:Folder = Join-Path $env:RUNNER_TEMP 'KOMET-setup'; New-Item -ItemType Directory -Force $script:Folder | Out-Null
$real = $env:SystemDrive
$env:SystemDrive = "${letter}:"
function Read-Host { if ($args[0] -match 'How many') { return '' }; return 'yes' }
function Assert-NotLocked { }
function Test-RestartWaiting { return $false }
try {
    $before = (Get-WindowsPlace).Partition.Size
    Invoke-StepSpace (Get-WindowsPlace)
    $after = Get-WindowsPlace
    Test-That 'a real NTFS partition gave up 4 GB' ([math]::Abs(($before - $after.Partition.Size) - 4GB) -le 2MB)
    Test-That 'the file on it is still there' ((Get-Content "${letter}:\kept.txt") -eq 'still here')
    Test-That 'the space belongs to no partition' ($after.Disk.LargestFreeExtent -ge 4GB - 2MB)
} finally { $env:SystemDrive = $real }

Test-That 'the virtual disk is not offered as a stick' (@(Get-StickList | Where-Object { $_.Number -eq $n }).Count -eq 0)
Test-That 'the disk Windows is on is not offered as a stick' (@(Get-StickList | Where-Object { $_.Number -eq (Get-WindowsPlace).Disk.Number }).Count -eq 0)

$image = Join-Path $env:RUNNER_TEMP 'image.bin'
$bytes = New-Object byte[] (64MB + 2048); (New-Object Random 3).NextBytes($bytes); [IO.File]::WriteAllBytes($image, $bytes)
$raw = Open-RawDisk $n $false
try {
    Test-That "the opened disk knows its size and that it is no USB stick (type $($raw.BusType))" ($raw.Size -eq 8192MB -and $raw.BusType -ne 7)
    $refused = $false
    try { Assert-RawStick $raw ([pscustomobject]@{ Size = [uint64]$raw.Size }) } catch { $refused = $true }
    Test-That 'and is refused because of it' $refused
} finally { $raw.Dispose() }

# From here on the virtual disk is called a stick, so that the script's own Write-Stick can be tried: once on a disk with
# a file system, broken off in the middle, and then again on what that leaves.
$style = { [string](Get-Disk -Number $n).PartitionStyle }
$stick = [pscustomobject]@{ Number = $n; Name = 'trial'; Size = [uint64]8192MB; UniqueId = 'trial'; Serial = 'trial'; Holds = '' }
$plan = [pscustomobject]@{ Path = $image; Sha256 = (Get-FileHash $image).Hash; Release = 'trial' }
function Get-StickList { return $stick }
function Assert-RawStick { }
Test-That 'the file system on the disk is seen' (@(Get-MountedFileSystem $n) -contains "${letter}:")
$whole = ${function:Write-ImageToStream}
function Write-ImageToStream($Source, $Target, [string]$Sha256) {
    $half = New-Object IO.MemoryStream (,([byte[]]$bytes[0..(32MB - 1)]))
    & $whole $half $Target $Sha256
}
$broke = ''
try { Write-Stick $stick $plan } catch { $broke = $_.Exception.Message }
Test-That "an attempt breaks off in the middle ($broke)" ($broke -match 'changed while')
Test-That "it leaves a disk without a partition table ($(& $style)), with no file system open" ((& $style) -eq 'RAW' -and @(Get-MountedFileSystem $n).Count -eq 0)
${function:Write-ImageToStream} = $whole
$again = ''
try { Write-Stick $stick $plan } catch { $again = $_.Exception.Message }
Test-That "the same stick is written again $again" ($again -eq '')
$raw = Open-RawDisk $n $false
$back = New-Object byte[] (64MB + 4096)
try { [void]$raw.Seek(0, 'Begin'); [void](Read-Full $raw $back $back.Length) } finally { $raw.Dispose() }
$sha = [Security.Cryptography.SHA256]::Create()
Test-That 'the raw writer put every byte on the disk' ([BitConverter]::ToString($sha.ComputeHash($back, 0, $bytes.Length)) -eq [BitConverter]::ToString($sha.ComputeHash($bytes)))

Set-Content $make "select vdisk file=""$file""`r`ndetach vdisk" -Encoding ASCII
& "$env:SystemRoot\System32\diskpart.exe" /s $make | Out-Null

$script:IsoPlan = Get-IsoPlan
Test-That "CachyOS' own pages are understood (release $($script:IsoPlan.Release))" ($script:IsoPlan.Release -match '^\d{6}$')
Write-WayBackFile
$b = Get-Content (Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'KOMET - back to normal start.cmd') -Raw
Test-That 'the way back from Safe Mode is on the desktop' ($b -match 'deletevalue \{current\} safeboot')
& "$env:SystemRoot\System32\bcdedit.exe" /set '{current}' safeboot minimal | Out-Null
Test-That 'Safe Mode can be set' ($LASTEXITCODE -eq 0)
Invoke-Native (Get-SystemTool 'bcdedit.exe') @('/deletevalue', '{current}', 'safeboot') | Out-Null
Test-That 'and taken away again' (-not ((& "$env:SystemRoot\System32\bcdedit.exe" /enum '{current}' | Out-String) -match 'safeboot'))
if ($bad) { throw "$bad check(s) failed" }
