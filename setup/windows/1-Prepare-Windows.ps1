#requires -Version 5.1
<#
.SYNOPSIS
    KOMET setup, part 1: gets a Windows laptop ready for CachyOS beside Windows.
.DESCRIPTION
    Looks at the laptop, then goes through numbered steps: backup and BitLocker, hibernation off, free space, the CachyOS
    file, the USB stick, the storage mode, and what to press next. Every step is explained first and does nothing until
    you type yes. It can be closed and started again: each step looks at the laptop itself to see whether it is done.
    It never deletes or formats a partition of the internal disk. The one thing it erases is the USB stick you name.
    The same steps by hand: README.md, Steps 2 to 5.
.PARAMETER CheckOnly
    Only looks. Changes nothing.
.PARAMETER WhatIf
    Goes through every step and says what it would do. Changes nothing and downloads nothing.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param([switch]$CheckOnly)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- what this script goes by

$script:DryRun = [bool]$WhatIfPreference
$script:Folder = $null          # ProgramData\KOMET-setup: the state, the log and the CachyOS file
$script:SuggestedGB = 400       # what the tested laptop was set up with
$script:MinimumGB = 200         # 126 GB were in use on the tested laptop with a model of 38 GB, before much work was kept on it
$script:KeepFreeGB = 50         # left free in C: so that Windows can go on updating itself
$script:SmallestStickGB = 7     # an "8 GB" stick has about 7.4
$script:LargeStickGB = 130      # above this it is more likely somebody's data disk than an empty stick
$script:MiB = 1048576
$script:IsoHost = 'https://iso.cachyos.org/desktop'
$script:IsoList = 'https://mirror.cachyos.org/ISO/desktop/'
# The release these files were written with. When it is the one downloaded, its checksum must be this one too.
$script:KnownIso = @{ '261123' = 'bb9d4c4091ef6445e78f1a67052d9d3f22bdff2608f3b2e226bac99bb0b708ec' }

# ---------------------------------------------------------------- talking to the person

function Write-Say([string]$Text = '', [string]$Color = 'Gray') { Write-Host $Text -ForegroundColor $Color }

function Write-Title([string]$Text) {
    Write-Host ''
    Write-Host ('=' * 78) -ForegroundColor DarkCyan
    Write-Host " $Text" -ForegroundColor Cyan
    Write-Host ('=' * 78) -ForegroundColor DarkCyan
}

function Write-SetupLog([string]$Text) {
    # Only the script's own sentences come here: never what the person typed, a key, a serial number or a name.
    if ($script:DryRun -or -not $script:Folder) { return }
    if (-not (Test-Path -LiteralPath $script:Folder)) { return }
    $line = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text
    [System.IO.File]::AppendAllText((Join-Path $script:Folder 'setup.log'), $line + "`r`n")
}

function Stop-Setup([string]$Text) {
    # Every refusal ends here. Nothing after it runs.
    throw (New-Object System.InvalidOperationException $Text)
}

function Read-Line([string]$Question) { return [string](Read-Host $Question) }

function Confirm-Yes([string]$Question) {
    # Only the word yes is a yes. Enter alone, y, or anything else is a no.
    if ($script:DryRun) { Write-Say "   (would ask) $Question" 'DarkGray'; return $true }
    return ((Read-Line "$Question  Type yes, or press Enter for no").Trim() -eq 'yes')
}

function Invoke-Change([string]$What, [scriptblock]$Do) {
    # The one door for everything that changes the laptop or the stick. With -WhatIf nothing passes it.
    if ($script:DryRun) { Write-Say "   WOULD DO: $What" 'Magenta'; return }
    Write-Say "   Doing: $What" 'White'
    Write-SetupLog "doing: $What"
    & $Do
    Write-SetupLog "done:  $What"
}

function Invoke-Native([string]$File, [string[]]$Arguments) {
    # Windows' own programs say failure by a number, which PowerShell would not stop for.
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $out = & $File @Arguments 2>&1 | Out-String; $code = $LASTEXITCODE } finally { $ErrorActionPreference = $saved }
    if ($code -ne 0) { Stop-Setup "$(Split-Path -Leaf $File) reported error $code. Nothing further was done. It said: $($out.Trim())" }
    return $out
}

function Get-SystemTool([string]$Name) { return (Join-Path (Join-Path $env:SystemRoot 'System32') $Name) }

# ---------------------------------------------------------------- what is remembered between two starts

function Read-State {
    $empty = @{}
    if (-not $script:Folder) { return $empty }
    $file = Join-Path $script:Folder 'state.json'
    if (-not (Test-Path -LiteralPath $file)) { return $empty }
    try {
        $read = Get-Content -LiteralPath $file -Raw | ConvertFrom-Json
        foreach ($p in $read.PSObject.Properties) { $empty[$p.Name] = $p.Value }
    } catch { Write-Say 'What was remembered from the last start cannot be read, so every step is asked again.' 'Yellow'; return @{} }
    return $empty
}

function Save-State([string]$Name, $Value) {
    if ($script:DryRun) { return }
    $state = Read-State
    $state[$Name] = $Value
    $file = Join-Path $script:Folder 'state.json'
    $text = $state | ConvertTo-Json
    [System.IO.File]::WriteAllText("$file.new", $text)
    Move-Item -LiteralPath "$file.new" -Destination $file -Force
}

function Initialize-Folder {
    $script:Folder = Join-Path $env:ProgramData 'KOMET-setup'
    if ($script:DryRun) { return }
    if (-not (Test-Path -LiteralPath $script:Folder)) { New-Item -ItemType Directory -Path $script:Folder | Out-Null }
}

# ---------------------------------------------------------------- looking at the laptop (reads only)

function Get-RegistryValue([string]$Path, [string]$Name) {
    try { return (Get-ItemProperty -LiteralPath $Path -Name $Name -ErrorAction Stop).$Name } catch { return $null }
}

function Test-Administrator {
    $me = New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())
    return $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Test-SafeMode {
    if ($env:SAFEBOOT_OPTION) { return $true }
    return ($null -ne (Get-RegistryValue 'HKLM:\SYSTEM\CurrentControlSet\Control\SafeBoot\Option' 'OptionValue'))
}

function Get-WindowsPlace {
    # C:, the partition it is and the disk it is on. Exactly one of each, or the script does not go on.
    $letter = ([string]$env:SystemDrive).TrimEnd(':')
    if ($letter -notmatch '^[A-Za-z]$') { Stop-Setup 'Windows does not say which drive it is on.' }
    $partition = @(Get-Partition -DriveLetter $letter)
    if ($partition.Count -ne 1) { Stop-Setup "Drive ${letter}: is not one single partition. This script does not handle that." }
    $disk = @(Get-Disk -Number $partition[0].DiskNumber)
    if ($disk.Count -ne 1) { Stop-Setup 'The disk Windows is on could not be told apart from the others.' }
    if (-not $partition[0].Guid -or -not $disk[0].UniqueId) { Stop-Setup 'The disk or the partition has no identity to check it by.' }
    return [pscustomobject]@{ Letter = $letter; Partition = $partition[0]; Disk = $disk[0]; Volume = (Get-Volume -DriveLetter $letter) }
}

function Assert-SamePlace($Before) {
    # Asked again right before the size of C: is changed: the same disk, the same partition, the same start and size.
    $now = Get-WindowsPlace
    $same = ($now.Disk.UniqueId -eq $Before.Disk.UniqueId) -and ($now.Disk.Number -eq $Before.Disk.Number) -and
        ($now.Partition.Guid -eq $Before.Partition.Guid) -and ($now.Partition.Offset -eq $Before.Partition.Offset) -and
        ($now.Partition.Size -eq $Before.Partition.Size) -and
        ($now.Partition.PartitionNumber -eq $Before.Partition.PartitionNumber)
    if (-not $same) { Stop-Setup 'The disk or the partition is not the one looked at a moment ago. Nothing was changed. Start this script again.' }
    return $now
}

function Get-StorageMode($Disk) {
    switch ([string]$Disk.BusType) {
        'RAID' { return 'RAID' }
        'NVMe' { return 'AHCI' }
        default { return 'unknown' }
    }
}

function Get-LockState([string]$Letter) {
    # BitLocker in one word. The recovery password is in these objects: it is never read, shown or passed on.
    if (-not (Get-Command Get-BitLockerVolume -ErrorAction SilentlyContinue)) { return 'unknown' }
    try { $v = @(Get-BitLockerVolume -MountPoint "${Letter}:") } catch { return 'unknown' }
    if ($v.Count -ne 1) { return 'unknown' }
    $volume = [string]$v[0].VolumeStatus
    $protection = [string]$v[0].ProtectionStatus
    if ($volume -eq 'FullyDecrypted') { return 'off' }
    if ($volume -notin @('FullyEncrypted', 'UsedSpaceOnlyEncrypted')) { return 'busy' }
    if ($protection -eq 'On') { return 'on' }
    if ($protection -eq 'Off') { return 'paused' }
    return 'unknown'
}

function Get-RecoveryKeyId([string]$Letter) {
    $v = Get-BitLockerVolume -MountPoint "${Letter}:"
    return @($v.KeyProtector | Where-Object { [string]$_.KeyProtectorType -eq 'RecoveryPassword' } |
        ForEach-Object { ([string]$_.KeyProtectorId).Trim('{', '}').Substring(0, 8).ToUpperInvariant() })
}

function Test-MainsPower {
    # Windows' own answer for the battery sign in the taskbar: Online, Offline or Unknown.
    try {
        Add-Type -AssemblyName System.Windows.Forms
        switch ([string][System.Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus) {
            'Online' { return $true }
            'Offline' { return $false }
            default { return $null }
        }
    } catch { return $null }
}

function Get-StartType {
    # 'UEFI', 'BIOS' or 'unknown', from Windows' own function. The registry value PEFirmwareType, which many guides read,
    # is only promised inside Windows' installer; the trial computer did not have it.
    if (-not ('KometFirmware' -as [type])) {
        Add-Type -TypeDefinition 'using System.Runtime.InteropServices; public static class KometFirmware { [DllImport("kernel32.dll", SetLastError = true)] [return: MarshalAs(UnmanagedType.Bool)] public static extern bool GetFirmwareType(out uint type); }'
    }
    $t = [uint32]0
    if (-not [KometFirmware]::GetFirmwareType([ref]$t)) { return 'unknown' }
    if ($t -eq 2) { return 'UEFI' }
    if ($t -eq 1) { return 'BIOS' }
    return 'unknown'
}

function Test-RestartWaiting {
    return ((Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') -or
        (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending'))
}

function Get-CardList {
    # Name and memory of the NVIDIA card. Windows' usual answer cannot count above 4 GB, so NVIDIA's own tool is asked
    # first, then the driver's registry entry.
    $smi = Get-SystemTool 'nvidia-smi.exe'
    if (Test-Path -LiteralPath $smi) {
        try {
            $rows = @((Invoke-Native $smi @('--query-gpu=name,memory.total', '--format=csv,noheader,nounits')) -split "`r?`n" | Where-Object { $_ -match ',' })
            if ($rows.Count) {
                return @($rows | ForEach-Object { $p = $_ -split ','; [pscustomobject]@{ Name = $p[0].Trim(); GB = [math]::Round([double]$p[1].Trim() / 1024, 1) } })
            }
        } catch { Write-SetupLog 'nvidia-smi did not answer; the registry is read instead' }
    }
    $class = 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}'
    return @(Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match 'NVIDIA' } | ForEach-Object {
            $name = $_.Name
            $size = $null
            foreach ($n in 0..9) {
                $key = '{0}\{1:d4}' -f $class, $n
                if ((Get-RegistryValue $key 'DriverDesc') -eq $name) { $size = Get-RegistryValue $key 'HardwareInformation.qwMemorySize' }
            }
            if ($size) { $size = [math]::Round([double]$size / 1GB, 1) }
            [pscustomobject]@{ Name = $name; GB = $size }
        })
}

function Test-Internet {
    try { Invoke-WebRequest -Uri $script:IsoList -UseBasicParsing -TimeoutSec 20 | Out-Null; return $true }
    catch { Write-SetupLog "CachyOS' server did not answer: $($_.Exception.GetType().Name)"; return $false }
}

function New-Finding([string]$What, [ValidateSet('GREEN', 'YELLOW', 'RED')][string]$Level, [string]$Found, [string]$Todo = '') {
    return [pscustomobject]@{ What = $What; Level = $Level; Found = $Found; Todo = $Todo }
}

function Get-Finding([string]$What, [string]$IfUnknown, [scriptblock]$Look) {
    # A question the laptop does not answer is never green.
    try { & $Look } catch { New-Finding $What $IfUnknown 'could not be read' 'Restart Windows and look again. If it stays, ask for help with this line.' }
}

function Get-Screening {
    $list = @()
    $list += Get-Finding 'Laptop' 'YELLOW' {
        $c = Get-CimInstance Win32_ComputerSystem
        if ($c.Model -match 'Precision 7780') { New-Finding 'Laptop' 'GREEN' "$($c.Manufacturer) $($c.Model)" }
        else { New-Finding 'Laptop' 'YELLOW' "$($c.Manufacturer) $($c.Model)" 'This guide was made on a Dell Precision 7780. Keys and BIOS menus can differ on yours.' }
    }
    $list += Get-Finding 'Processor' 'YELLOW' {
        $p = @(Get-CimInstance Win32_Processor)[0]
        if ($p.Name -match '13950HX') { New-Finding 'Processor' 'GREEN' $p.Name.Trim() }
        else { New-Finding 'Processor' 'YELLOW' $p.Name.Trim() 'KOMET was measured on an i9-13950HX. Another one can work, at another speed.' }
    }
    $list += Get-Finding 'Memory' 'RED' {
        $gb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
        if ($gb -ge 120) { New-Finding 'Memory' 'GREEN' "$gb GB" }
        elseif ($gb -ge 60) { New-Finding 'Memory' 'YELLOW' "$gb GB" 'KOMET was only ever run with 128 GB. The model file alone is 15 GB. Expect less, or trouble.' }
        else { New-Finding 'Memory' 'RED' "$gb GB" 'Too little: the 15 GB model and the rest do not fit. Do not go on with this laptop.' }
    }
    $list += Get-Finding 'Graphics card' 'RED' {
        $cards = @(Get-CardList)
        if ($cards.Count -eq 0) { New-Finding 'Graphics card' 'RED' 'no NVIDIA card found' 'KOMET needs an NVIDIA card with 12 GB. If yours has one, install its driver from Dell and look again.' }
        else {
            $c = @($cards | Sort-Object { [double]$_.GB } -Descending)[0]
            if ($null -eq $c.GB) { New-Finding 'Graphics card' 'YELLOW' "$($c.Name), memory not readable" 'Look in Task Manager, Performance, GPU: dedicated memory must be 12 GB. If it is less, stop.' }
            elseif ($c.GB -lt 11) { New-Finding 'Graphics card' 'RED' "$($c.Name), $($c.GB) GB" 'Too little card memory: 12 GB are needed. Do not go on with this laptop.' }
            elseif ($c.Name -match 'RTX 4000') { New-Finding 'Graphics card' 'GREEN' "$($c.Name), $($c.GB) GB" }
            else { New-Finding 'Graphics card' 'YELLOW' "$($c.Name), $($c.GB) GB" 'Enough memory, but KOMET was only measured on an RTX 4000 Ada.' }
        }
    }
    $place = $null
    try { $place = Get-WindowsPlace } catch { Write-SetupLog 'the disk Windows is on could not be read' }
    if (-not $place) { $list += New-Finding 'Disk' 'RED' 'could not be read' 'Do not go on. This script must know exactly which disk Windows is on.' }
    else {
        $list += Get-Finding 'Disk' 'RED' {
            $gb = [math]::Round($place.Disk.Size / 1GB)
            $mode = Get-StorageMode $place.Disk
            if ([string]$place.Disk.PartitionStyle -ne 'GPT') { New-Finding 'Disk' 'RED' "$gb GB, not GPT" 'CachyOS is put beside Windows only on a GPT disk here. Do not go on.' }
            elseif ($place.Disk.BusType -in @('USB', 'Storage Spaces', 'iSCSI')) { New-Finding 'Disk' 'RED' "$gb GB on $($place.Disk.BusType)" 'Windows is not on a plain internal disk. Do not go on.' }
            elseif ($gb -lt 450) { New-Finding 'Disk' 'RED' "$gb GB" 'Too small for Windows and KOMET side by side.' }
            elseif ($mode -eq 'unknown') { New-Finding 'Disk' 'YELLOW' "$gb GB on $($place.Disk.BusType)" 'Not the NVMe disk this was made for.' }
            else { New-Finding 'Disk' 'GREEN' "$gb GB" }
        }
        $list += Get-Finding 'Disk health' 'YELLOW' {
            $p = @(Get-PhysicalDisk | Where-Object { [string]$_.DeviceId -eq [string]$place.Disk.Number })
            $words = "$($place.Disk.HealthStatus)"
            if ($p.Count -eq 1) { $words = "$words / $($p[0].HealthStatus)" }
            if ($words -match 'Unhealthy|Warning' -or [string]$place.Volume.HealthStatus -notin @('Healthy', '')) {
                New-Finding 'Disk health' 'RED' $words 'Save your files elsewhere now. Do not change partitions on a disk that reports trouble.'
            } elseif ($words -match '^Healthy') { New-Finding 'Disk health' 'GREEN' $words }
            else { New-Finding 'Disk health' 'YELLOW' $words 'Windows does not say clearly. Dell''s own test: restart, press F12, Diagnostics.' }
        }
        $list += Get-Finding 'Space' 'RED' {
            $free = [math]::Floor($place.Volume.SizeRemaining / 1GB)
            $open = [math]::Floor($place.Disk.LargestFreeExtent / 1GB)
            $found = "$free GB free in $($place.Letter):, $open GB not in any partition"
            if ($open -ge $script:MinimumGB) { New-Finding 'Space' 'GREEN' $found }
            elseif ($free -ge ($script:SuggestedGB + $script:KeepFreeGB)) { New-Finding 'Space' 'GREEN' $found }
            elseif ($free -ge ($script:MinimumGB + $script:KeepFreeGB)) { New-Finding 'Space' 'YELLOW' $found "Enough for the least ($($script:MinimumGB) GB), not for the suggested $($script:SuggestedGB) GB." }
            else { New-Finding 'Space' 'RED' $found "At least $($script:MinimumGB + $script:KeepFreeGB) GB must be free in $($place.Letter):. Move or delete files, empty the Recycle Bin, look again." }
        }
    }
    $list += Get-Finding 'Start type' 'RED' {
        $t = Get-StartType
        if ($t -eq 'UEFI') { New-Finding 'Start type' 'GREEN' 'UEFI' }
        elseif ($t -eq 'BIOS') { New-Finding 'Start type' 'RED' 'old BIOS mode' 'CachyOS needs UEFI here. Do not go on.' }
        else { New-Finding 'Start type' 'RED' 'could not be read' 'Do not go on.' }
    }
    $list += Get-Finding 'Secure Boot' 'YELLOW' {
        if (Confirm-SecureBootUEFI) { New-Finding 'Secure Boot' 'YELLOW' 'on' 'You turn it off in the BIOS near the end. The last page says when and how. Not now.' }
        else { New-Finding 'Secure Boot' 'GREEN' 'off' }
    }
    if ($place) {
        $list += Get-Finding 'Storage mode' 'YELLOW' {
            switch (Get-StorageMode $place.Disk) {
                'AHCI' { New-Finding 'Storage mode' 'GREEN' 'AHCI/NVMe' }
                'RAID' { New-Finding 'Storage mode' 'YELLOW' 'RAID (Intel VMD)' 'The CachyOS installer may not see the disk like this. Step 7 changes it. Do not change it in the BIOS yourself before that.' }
                default { New-Finding 'Storage mode' 'YELLOW' "$($place.Disk.BusType)" 'Not one of the two modes this guide knows.' }
            }
        }
        $list += Get-Finding 'BitLocker' 'RED' {
            switch (Get-LockState $place.Letter) {
                'off' { New-Finding 'BitLocker' 'GREEN' "$($place.Letter): is not encrypted" }
                'on' { New-Finding 'BitLocker' 'YELLOW' 'on' 'Step 2 makes sure you have the recovery key, then pauses it.' }
                'paused' { New-Finding 'BitLocker' 'YELLOW' 'encrypted, protection not on' 'Step 2 looks at the recovery key. Windows can turn protection on by itself later.' }
                'busy' { New-Finding 'BitLocker' 'RED' 'encrypting or decrypting right now' 'Leave the laptop on mains until it has finished, then look again.' }
                default { New-Finding 'BitLocker' 'RED' 'could not be read' 'Do not go on until this can be read.' }
            }
        }
    }
    $list += Get-Finding 'Hibernation' 'YELLOW' {
        $h = Get-RegistryValue 'HKLM:\SYSTEM\CurrentControlSet\Control\Power' 'HibernateEnabled'
        $f = Get-RegistryValue 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power' 'HiberbootEnabled'
        if ($h -eq 0) { New-Finding 'Hibernation' 'GREEN' 'off, and Fast Startup with it' }
        elseif ($null -eq $h) { New-Finding 'Hibernation' 'YELLOW' 'could not be read' 'Step 3 turns it off.' }
        else { New-Finding 'Hibernation' 'YELLOW' ('on; Fast Startup ' + $(if ($f -eq 0) { 'off' } else { 'on' })) 'Step 3 turns both off, so that Windows really closes its disk when it shuts down.' }
    }
    $list += Get-Finding 'Mains power' 'YELLOW' {
        switch (Test-MainsPower) {
            $true { New-Finding 'Mains power' 'GREEN' 'plugged in' }
            $false { New-Finding 'Mains power' 'YELLOW' 'on battery' 'Plug the charger in. The steps that change the disk do not start on battery.' }
            default { New-Finding 'Mains power' 'YELLOW' 'could not be read' 'Make sure the charger is plugged in.' }
        }
    }
    $list += Get-Finding 'Internet' 'YELLOW' {
        if (Test-Internet) { New-Finding 'Internet' 'GREEN' 'CachyOS'' server answers' }
        else { New-Finding 'Internet' 'YELLOW' 'CachyOS'' server does not answer' 'Needed for step 5. Check the connection; a company network may block it.' }
    }
    $list += Get-Finding 'Windows' 'YELLOW' {
        $o = Get-CimInstance Win32_OperatingSystem
        $w = "$($o.Caption), build $($o.BuildNumber)"
        if (Test-RestartWaiting) { New-Finding 'Windows' 'YELLOW' $w 'An update is waiting for a restart. Restart Windows first, then start this again.' }
        elseif ([int]$o.BuildNumber -ge 22000) { New-Finding 'Windows' 'GREEN' $w }
        else { New-Finding 'Windows' 'YELLOW' $w 'Made for Windows 11.' }
    }
    return $list
}

function Show-Screening($List) {
    $colors = @{ GREEN = 'Green'; YELLOW = 'Yellow'; RED = 'Red' }
    foreach ($f in $List) {
        Write-Host ('  {0,-7} {1,-14} {2}' -f $f.Level, $f.What, $f.Found) -ForegroundColor $colors[$f.Level]
        if ($f.Todo) { Write-Say "          -> $($f.Todo)" }
    }
    $red = @($List | Where-Object { $_.Level -eq 'RED' }).Count
    $yellow = @($List | Where-Object { $_.Level -eq 'YELLOW' }).Count
    Write-Say ''
    if ($red) { Write-Say "  $red line(s) are red. This laptop is not ready, and the script does not go on past this point." 'Red' }
    elseif ($yellow) { Write-Say "  Nothing is red. $yellow line(s) are yellow: read what each says." 'Yellow' }
    else { Write-Say '  Everything is green.' 'Green' }
}

# ---------------------------------------------------------------- the steps

function Invoke-StepBackup {
    Write-Title 'Step 1 of 8: your backup'
    Write-Say 'The next steps make C: smaller, change how the laptop reads its disk, and put a second system on it.'
    Write-Say 'They are ordinary steps and none of them deletes your files. If one goes wrong anyway, for example because'
    Write-Say 'the power fails, a backup on ANOTHER disk or in the cloud is what brings your files back.'
    Write-Say 'Copy what you cannot lose now. Open two of the copied files from the backup to see that they really open.'
    if (-not (Confirm-Yes 'Is everything you cannot lose copied to another disk or the cloud, and did you open some of it there?')) {
        Stop-Setup 'Good that you were honest. Make the backup, then start this script again.'
    }
    Save-State 'backup' (Get-Date -Format 's')
}

function Invoke-StepBitLocker($Place) {
    Write-Title 'Step 2 of 8: BitLocker'
    $state = Get-LockState $Place.Letter
    if ($state -eq 'off') { Write-Say "$($Place.Letter): is not encrypted. Nothing to do." 'Green'; return }
    if ($state -in @('busy', 'unknown')) { Stop-Setup 'BitLocker is working on the disk or could not be read. Leave the laptop on mains, wait, and start this again.' }
    if ($state -eq 'paused' -and (Read-State).ContainsKey('key')) {
        Write-Say 'You showed earlier that you have the recovery key, and the protection is paused. Nothing to do.' 'Green'; return
    }
    Write-Say 'Your Windows disk is encrypted with BitLocker. After a change to how the laptop starts, Windows can ask for a'
    Write-Say '48-digit recovery key. Without that key your files are gone for good; neither Dell nor Microsoft can open them.'
    Write-Say 'So first make sure that you have the key somewhere that is not this laptop:'
    Write-Say '  own Microsoft account:   https://aka.ms/myrecoverykey   (open it on your phone)'
    Write-Say '  work or school account:  https://aka.ms/aadrecoverykey  (or ask your IT department)'
    Write-Say '  or the paper or file you kept when BitLocker was turned on.'
    Write-Say 'Every key there has a Key ID beside it. This script wants the first 8 characters of the KEY ID, to see that it'
    Write-Say 'is the key of this laptop. Never type the 48-digit key itself here. Do not save it on the USB stick.'
    $ids = @(Get-RecoveryKeyId $Place.Letter)
    if ($ids.Count -eq 0) {
        Stop-Setup ('This disk is encrypted and has no recovery key at all. In Windows search for "Manage BitLocker" and choose "Back up your ' +
            'recovery key", or turn BitLocker or Device encryption off and wait until it has finished. Then start this again.')
    }
    if ($script:DryRun) { Write-Say '   (would ask) The first 8 characters of the Key ID' 'DarkGray' }
    else {
        $good = $false
        foreach ($try in 1..3) {
            $typed = (Read-Line 'First 8 characters of the Key ID beside your saved key').Trim().Trim('{', '}').ToUpperInvariant()
            if ($typed.Length -ge 8 -and $ids -contains $typed.Substring(0, 8)) { $good = $true; break }
            Write-Say '  That is not the ID of this laptop''s key. A Microsoft account can list keys of several computers.' 'Yellow'
        }
        if (-not $good) { Stop-Setup 'The saved key could not be matched to this laptop, so nothing was changed. Find the right key first.' }
        Write-Say '  That is the key of this laptop.' 'Green'
        if (-not (Confirm-Yes 'Can you also read the 48 digits right now on something that is not this laptop?')) {
            Stop-Setup 'Write the 48 digits down or open them on your phone first. Nothing was changed.'
        }
    }
    Write-Say ''
    Write-Say 'Next the protection is paused. Your files stay encrypted, but until you turn protection on again, someone who has'
    Write-Say 'the laptop in hand could read them. It stays paused over restarts, until you turn it on again at the end:'
    Write-Say '  Resume-BitLocker -MountPoint C:       (docs/TROUBLESHOOTING.md says when, and what Limine does to it)'
    if (-not (Confirm-Yes 'Pause BitLocker protection now?')) { Stop-Setup 'Nothing was changed. The next steps need it paused.' }
    Invoke-Change 'pause BitLocker protection until it is resumed by hand' {
        Suspend-BitLocker -MountPoint "$($Place.Letter):" -RebootCount 0 | Out-Null
        if ((Get-LockState $Place.Letter) -ne 'paused') { Stop-Setup 'Windows says that protection is still on. Nothing further was done.' }
        Save-State 'key' 'shown'
    }
}

function Assert-NotLocked([string]$Letter) {
    if ($script:DryRun) { return }
    if ((Get-LockState $Letter) -notin @('off', 'paused')) { Stop-Setup 'BitLocker protection is on, or could not be read. Go through step 2 again before this step.' }
}

function Assert-MainsPower {
    if ($script:DryRun) { return }
    if ((Test-MainsPower) -eq $false) { Stop-Setup 'The laptop runs on its battery. Plug the charger in and start this again.' }
}

function Invoke-StepHibernation {
    Write-Title 'Step 3 of 8: hibernation and Fast Startup off'
    if ((Get-RegistryValue 'HKLM:\SYSTEM\CurrentControlSet\Control\Power' 'HibernateEnabled') -eq 0) {
        Write-Say 'Hibernation is off, and Fast Startup with it. Nothing to do.' 'Green'; return
    }
    Write-Say 'With Fast Startup, "Shut down" only puts Windows into a deep sleep, and its disk stays half open. A second system'
    Write-Say 'that touches it then can damage it. Turning hibernation off ends that, and gives back some space in C:.'
    Write-Say 'What you lose: "Hibernate" in the power menu. Sleep stays. Back again: powercfg /H on'
    if (-not (Confirm-Yes 'Turn hibernation and Fast Startup off?')) { Stop-Setup 'Nothing was changed. CachyOS beside Windows needs this.' }
    Invoke-Change 'powercfg /H off' {
        Invoke-Native (Get-SystemTool 'powercfg.exe') @('/H', 'off') | Out-Null
        if ((Get-RegistryValue 'HKLM:\SYSTEM\CurrentControlSet\Control\Power' 'HibernateEnabled') -ne 0) { Stop-Setup 'Windows says that hibernation is still on.' }
    }
}

function Get-ShrinkPlan($Place, [double]$WantGB) {
    # The new size of C:, or why not. Counting only; nothing is changed here.
    $limits = Get-PartitionSupportedSize -DiskNumber $Place.Disk.Number -PartitionNumber $Place.Partition.PartitionNumber
    $most = [math]::Min([double]($Place.Partition.Size - $limits.SizeMin), [double]($Place.Volume.SizeRemaining - $script:KeepFreeGB * 1GB))
    $mostGB = [math]::Max(0, [math]::Floor($most / 1GB))
    $new = [math]::Floor(($Place.Partition.Size - $WantGB * 1GB) / $script:MiB) * $script:MiB
    $ok = ($WantGB -ge $script:MinimumGB) -and ($WantGB -le $mostGB) -and ($new -ge $limits.SizeMin)
    return [pscustomobject]@{ Ok = $ok; MostGB = $mostGB; NewSize = [uint64][math]::Max([double]0, [double]$new) }
}

function Show-ShrinkHelp([double]$MostGB) {
    Write-Say "Windows can give up $MostGB GB now, and at least $($script:MinimumGB) GB are needed. Usual reasons, in the order to try:" 'Yellow'
    Write-Say '  1. Too little free space. Move large files away, empty the Recycle Bin, run Disk Cleanup.'
    Write-Say '  2. A file that cannot be moved sits near the end of C:. Turn System Protection off for C: (search "Create a'
    Write-Say '     restore point"), and the page file off (search "View advanced system settings", Performance, Advanced,'
    Write-Say '     Virtual memory: No paging file), restart, try again, and turn both on again afterwards.'
    Write-Say '  3. Event Viewer, Windows Logs, Application, event 259 from Defrag names the file that is in the way.'
    Write-Say '  Do not use another partition program to force it.'
}

function Read-Amount([double]$MostGB) {
    if ($script:DryRun) { return [double][math]::Min($script:SuggestedGB, [math]::Max($MostGB, $script:MinimumGB)) }
    $suggest = [math]::Min($script:SuggestedGB, $MostGB)
    foreach ($try in 1..5) {
        $typed = (Read-Line "How many GB for CachyOS? Between $($script:MinimumGB) and $MostGB; Enter for $suggest").Trim()
        if ($typed -eq '') { return [double]$suggest }
        if ($typed -match '^\d{1,5}$' -and [int]$typed -ge $script:MinimumGB -and [int]$typed -le $MostGB) { return [double]$typed }
        Write-Say '  A whole number between those two, please.' 'Yellow'
    }
    Stop-Setup 'No usable number was given. Nothing was changed.'
}

function Invoke-StepSpace($Place) {
    Write-Title 'Step 4 of 8: free space for CachyOS'
    $open = [math]::Floor($Place.Disk.LargestFreeExtent / 1GB)
    if ($open -ge $script:MinimumGB) {
        Write-Say "The disk already has $open GB in one piece that belong to no partition. That is what CachyOS will use." 'Green'
        return
    }
    Write-Say "Windows' drive $($Place.Letter): is made smaller. What it gives up belongs to nobody until you give it to CachyOS in its"
    Write-Say 'installer. No partition is deleted or formatted, and your files stay where they are.'
    Write-Say "Suggested: $($script:SuggestedGB) GB, as on the tested laptop. The least: $($script:MinimumGB) GB. The model is 15 GB,"
    Write-Say 'and with the system and its working space 126 GB were in use there with a larger model, before much of one''s own was kept.'
    Assert-MainsPower
    Assert-NotLocked $Place.Letter
    if (Test-RestartWaiting) { Stop-Setup 'A Windows update is waiting for a restart. Restart first, then start this again.' }
    $plan = Get-ShrinkPlan $Place $script:SuggestedGB
    if ($plan.MostGB -lt $script:MinimumGB) {
        Show-ShrinkHelp $plan.MostGB
        if ($script:DryRun) { return }
        Stop-Setup 'There is not enough space to give up yet. Nothing was changed.'
    }
    $want = Read-Amount $plan.MostGB
    $plan = Get-ShrinkPlan $Place $want
    if (-not $plan.Ok) { Stop-Setup 'That amount does not fit any more. Nothing was changed. Start this again.' }
    Write-Say ''
    Write-Say ('   {0}: now {1:n1} GB, afterwards {2:n1} GB. For CachyOS: {3} GB.' -f $Place.Letter, ($Place.Partition.Size / 1GB), ($plan.NewSize / 1GB), $want) 'White'
    Write-Say '   This can take a while. Do not switch the laptop off and do not close the lid.'
    if (-not (Confirm-Yes "Make $($Place.Letter): smaller by $want GB?")) { Stop-Setup 'Nothing was changed.' }
    Invoke-Change 'look for errors in the file system of C: (a wrong file system must not be resized)' {
        $r = [string](Repair-Volume -DriveLetter $Place.Letter -Scan)
        if ($r -ne 'NoErrorsFound') { Stop-Setup "Windows found something to repair ($r). In an administrator window run: chkdsk $($Place.Letter): /f   then restart, and start this again." }
    }
    Invoke-Change "make $($Place.Letter): smaller by $want GB" {
        $now = Assert-SamePlace $Place
        Resize-Partition -DiskNumber $now.Disk.Number -PartitionNumber $now.Partition.PartitionNumber -Size $plan.NewSize -Confirm:$false
        $after = Get-WindowsPlace
        if ($after.Partition.Guid -ne $now.Partition.Guid -or [math]::Abs([double]$after.Partition.Size - [double]$plan.NewSize) -gt $script:MiB) {
            Stop-Setup "Windows does not report the size that was asked for. Look at it in Disk Management before anything else."
        }
        Write-Say ('   Done. {0} GB now belong to no partition. Leave them so; do not make a drive of them in Windows.' -f [math]::Floor($after.Disk.LargestFreeExtent / 1GB)) 'Green'
    }
}

function Get-NewestRelease([string]$Page) {
    # The folder list names the releases as six digits, year month day. The highest is the newest.
    $all = @([regex]::Matches($Page, 'href="(?:\./)?(\d{6})/"') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
    if ($all.Count -eq 0) { Stop-Setup 'CachyOS'' list of releases could not be read. Use the way by hand in README.md, Step 4.' }
    return $all[-1]
}

function Read-ChecksumText([string]$Text, [string]$FileName) {
    # One line: 64 hexadecimal digits, then the file's name. Anything else is not a checksum file.
    foreach ($line in ($Text -split "`r?`n")) {
        if ($line -match '^\s*([0-9a-fA-F]{64})\s+\*?(\S+)\s*$' -and ($Matches[2] -split '/')[-1] -eq $FileName) { return $Matches[1].ToLowerInvariant() }
    }
    Stop-Setup "The official checksum of $FileName could not be read."
}

function Get-WebText([string]$Uri) {
    $r = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec 60
    if ($r.Content -is [byte[]]) { return [System.Text.Encoding]::ASCII.GetString($r.Content) }
    return [string]$r.Content
}

function Get-IsoPlan {
    $release = Get-NewestRelease (Get-WebText $script:IsoList)
    $name = "cachyos-desktop-linux-$release.iso"
    $url = "$($script:IsoHost)/$release/$name"
    $sum = Read-ChecksumText (Get-WebText "$url.sha256") $name
    $second = Read-ChecksumText (Get-WebText "$($script:IsoList)$release/$name.sha256") $name
    if ($sum -ne $second) { Stop-Setup 'CachyOS'' two servers name different checksums for the same file. Do not use it. Try again tomorrow.' }
    if ($script:KnownIso.ContainsKey($release) -and $script:KnownIso[$release] -ne $sum) {
        Stop-Setup 'The checksum on CachyOS'' server is not the one these setup files know for this release. Do not use the file. Tell the person who sent you here.'
    }
    return [pscustomobject]@{ Release = $release; Name = $name; Url = $url; Sha256 = $sum; Path = (Join-Path $script:Folder $name) }
}

function Test-FileSum([string]$Path, [string]$Sha256) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    return ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() -eq $Sha256.ToLowerInvariant())
}

function Invoke-StepDownload {
    Write-Title 'Step 5 of 8: the CachyOS file'
    Write-Say 'CachyOS'' desktop edition comes as one file of about 3 GB, from CachyOS'' own server. Afterwards its checksum, a'
    Write-Say 'kind of fingerprint, is compared with the official one: one wrong bit, and the file is refused.'
    $plan = Get-IsoPlan
    Write-Say "   Newest release: $($plan.Release)   $($plan.Url)" 'White'
    if (Test-FileSum $plan.Path $plan.Sha256) { Write-Say 'The file is already here and its checksum is right.' 'Green'; return $plan }
    if (-not (Confirm-Yes 'Download it?')) { Stop-Setup 'Nothing was downloaded.' }
    Invoke-Change "download $($plan.Name) and compare its checksum" {
        $part = "$($plan.Path).part"
        if (Test-Path -LiteralPath $part) { Write-Say '   Going on where the last download stopped.' }
        if (-not (Test-FileSum $part $plan.Sha256)) {
            # curl.exe is part of Windows. -C - goes on with a broken download; only https is allowed, also after a redirect.
            & (Get-SystemTool 'curl.exe') --fail --location --proto '=https' --proto-redir '=https' --retry 5 --retry-delay 5 -C - --output $part $plan.Url
            if ($LASTEXITCODE -ne 0) { Stop-Setup "The download stopped (curl error $LASTEXITCODE). What has arrived is kept: start this again and it goes on from there." }
        }
        Write-Say '   Comparing the checksum ...'
        if (-not (Test-FileSum $part $plan.Sha256)) {
            Remove-Item -LiteralPath $part
            Stop-Setup 'The checksum is wrong, so the file was deleted and not used. Start this again to download it afresh.'
        }
        Move-Item -LiteralPath $part -Destination $plan.Path -Force
        Write-Say '   The checksum is right.' 'Green'
    }
    return $plan
}

# ---------------------------------------------------------------- the USB stick

$script:RawDiskSource = @'
using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

// A disk of Windows as a stream of bytes. It knows on its own handle what the disk is: how it is connected, whether its
// medium is removable, and how large it is. So the disk that was checked and the disk that is written are the same one.
public sealed class KometRawDisk : Stream
{
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr sec, uint how, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool DeviceIoControl(SafeFileHandle h, uint code, byte[] i, int il, byte[] o, int ol, out int got, IntPtr ov);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool ReadFile(SafeFileHandle h, IntPtr buf, int n, out int got, IntPtr ov);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool WriteFile(SafeFileHandle h, IntPtr buf, int n, out int got, IntPtr ov);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetFilePointerEx(SafeFileHandle h, long to, out long now, uint how);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool FlushFileBuffers(SafeFileHandle h);

    readonly SafeFileHandle handle;
    readonly bool write;
    long at;
    public int BusType { get; private set; }
    public bool Removable { get; private set; }
    public long Size { get; private set; }

    public KometRawDisk(int number, bool forWriting)
    {
        write = forWriting;
        handle = CreateFile(@"\\.\PhysicalDrive" + number, forWriting ? 0xC0000000u : 0x80000000u, 3, IntPtr.Zero, 3, 0, IntPtr.Zero);
        if (handle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            int got;
            byte[] answer = new byte[1024];
            // IOCTL_STORAGE_QUERY_PROPERTY, StorageDeviceProperty: STORAGE_DEVICE_DESCRIPTOR
            if (!DeviceIoControl(handle, 0x2D1400, new byte[12], 12, answer, answer.Length, out got, IntPtr.Zero) || got < 32)
                throw new Win32Exception(Marshal.GetLastWin32Error());
            Removable = answer[10] != 0;
            BusType = BitConverter.ToInt32(answer, 28);
            byte[] length = new byte[8];
            // IOCTL_DISK_GET_LENGTH_INFO
            if (!DeviceIoControl(handle, 0x7405C, null, 0, length, 8, out got, IntPtr.Zero) || got != 8)
                throw new Win32Exception(Marshal.GetLastWin32Error());
            Size = BitConverter.ToInt64(length, 0);
        }
        catch { handle.Dispose(); throw; }
    }

    public override bool CanRead { get { return true; } }
    public override bool CanWrite { get { return write; } }
    public override bool CanSeek { get { return true; } }
    public override long Length { get { return Size; } }
    public override long Position { get { return at; } set { Seek(value, SeekOrigin.Begin); } }
    public override void SetLength(long value) { throw new NotSupportedException(); }

    public override long Seek(long offset, SeekOrigin origin)
    {
        if (origin != SeekOrigin.Begin) throw new NotSupportedException();
        long now;
        if (!SetFilePointerEx(handle, offset, out now, 0) || now != offset) throw new Win32Exception(Marshal.GetLastWin32Error());
        at = now;
        return at;
    }

    public override int Read(byte[] buffer, int offset, int count)
    {
        if (offset < 0 || count < 0 || offset + count > buffer.Length) throw new ArgumentException("range");
        GCHandle pin = GCHandle.Alloc(buffer, GCHandleType.Pinned);
        try
        {
            int got;
            if (!ReadFile(handle, IntPtr.Add(pin.AddrOfPinnedObject(), offset), count, out got, IntPtr.Zero)) throw new Win32Exception(Marshal.GetLastWin32Error());
            at += got;
            return got;
        }
        finally { pin.Free(); }
    }

    public override void Write(byte[] buffer, int offset, int count)
    {
        if (!write) throw new NotSupportedException();
        if (offset < 0 || count < 0 || offset + count > buffer.Length) throw new ArgumentException("range");
        if (at + count > Size) throw new IOException("past the end of the disk");
        GCHandle pin = GCHandle.Alloc(buffer, GCHandleType.Pinned);
        try
        {
            int got;
            if (!WriteFile(handle, IntPtr.Add(pin.AddrOfPinnedObject(), offset), count, out got, IntPtr.Zero)) throw new Win32Exception(Marshal.GetLastWin32Error());
            if (got != count) throw new IOException("the disk took fewer bytes than it was given");
            at += got;
        }
        finally { pin.Free(); }
    }

    public override void Flush() { if (write && !FlushFileBuffers(handle)) throw new Win32Exception(Marshal.GetLastWin32Error()); }
    protected override void Dispose(bool disposing) { if (disposing) handle.Dispose(); base.Dispose(disposing); }
}
'@

function Open-RawDisk([int]$Number, [bool]$ForWriting) {
    if (-not ('KometRawDisk' -as [type])) { Add-Type -TypeDefinition $script:RawDiskSource -Language CSharp }
    return New-Object KometRawDisk $Number, $ForWriting
}

function Get-StickList {
    # Two sources of Windows must agree that it is a USB stick, and it must not be anything Windows itself uses.
    # Everything that is not clearly a removable stick is left out rather than shown.
    $windows = Get-WindowsPlace
    $drives = @(Get-CimInstance Win32_DiskDrive)
    $list = @()
    foreach ($d in @(Get-Disk)) {
        if ([string]$d.BusType -ne 'USB') { continue }
        if ($d.Number -eq $windows.Disk.Number -or $d.UniqueId -eq $windows.Disk.UniqueId) { continue }
        if ($d.IsBoot -or $d.IsSystem -or $d.IsReadOnly) { continue }
        if ([double]$d.Size -lt $script:SmallestStickGB * 1e9) { continue }
        $w = @($drives | Where-Object { $_.Index -eq $d.Number })
        if ($w.Count -ne 1 -or [string]$w[0].MediaType -ne 'Removable Media') { continue }
        $parts = @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue)
        $letters = @($parts | Where-Object { $_.DriveLetter } | ForEach-Object { [string]$_.DriveLetter })
        if ($letters -contains $windows.Letter) { continue }
        $holds = @(foreach ($l in $letters) {
                $v = Get-Volume -DriveLetter $l -ErrorAction SilentlyContinue
                if ($v) { '{0}: "{1}", {2:n1} GB used' -f $l, $v.FileSystemLabel, (($v.Size - $v.SizeRemaining) / 1GB) }
            })
        if ($holds.Count -eq 0) { $holds = @(if ($parts.Count) { "$($parts.Count) partition(s) Windows cannot read" } else { 'nothing Windows can read' }) }
        $list += [pscustomobject]@{
            Number = [int]$d.Number; Name = ([string]$d.FriendlyName).Trim(); Size = [uint64]$d.Size
            UniqueId = [string]$d.UniqueId; Serial = [string]$d.SerialNumber; Holds = ($holds -join '; ')
        }
    }
    return $list
}

function Assert-SameStick($Stick) {
    # Asked again right before the stick is erased and again before it is written.
    $now = @(Get-StickList | Where-Object { $_.Number -eq $Stick.Number })
    if ($now.Count -ne 1 -or $now[0].UniqueId -ne $Stick.UniqueId -or $now[0].Serial -ne $Stick.Serial -or
        $now[0].Name -ne $Stick.Name -or $now[0].Size -ne $Stick.Size) {
        Stop-Setup 'The stick is not the one you chose any more: it was pulled out or changed. Nothing further was written. Start this step again.'
    }
}

function Assert-RawStick($Raw, $Stick) {
    # The same question put to the opened disk itself. 7 is USB in Windows' list of bus types.
    if ($Raw.BusType -ne 7 -or -not $Raw.Removable -or [uint64]$Raw.Size -ne $Stick.Size) {
        Stop-Setup 'The opened disk is not the USB stick you chose. Nothing was written to it.'
    }
}

function Select-Stick {
    $list = @(Get-StickList)
    if ($list.Count -eq 0) {
        Stop-Setup ('No USB stick was found that this script would use. Plug in a stick of 8 GB or more. Drives that Windows does not call ' +
            'removable (USB disks and some fast sticks) are left out on purpose; for those use Rufus, see README.md, Step 4.')
    }
    foreach ($s in $list) { Write-Say ('   [{0}]  {1}   {2:n1} GB   on it: {3}' -f $s.Number, $s.Name, ($s.Size / 1e9), $s.Holds) 'White' }
    if ($script:DryRun) { return $list[0] }
    $same = @($list | Group-Object Name | Where-Object { $_.Count -gt 1 })
    if ($same.Count) { Stop-Setup 'Two sticks have the same name, so they cannot be told apart by it. Pull one out and start this step again.' }
    $typed = (Read-Line 'Number in the brackets of the stick to erase').Trim()
    $stick = @($list | Where-Object { [string]$_.Number -eq $typed })
    if ($stick.Count -ne 1) { Stop-Setup 'That is not one of the numbers shown. Nothing was changed.' }
    $stick = $stick[0]
    if (-not $stick.Name) { Stop-Setup 'This stick does not say its name, so it cannot be confirmed by it. Use another one.' }
    if ($stick.Size -gt $script:LargeStickGB * 1e9) {
        Write-Say "   This one is unusually large for the purpose ($([math]::Round($stick.Size / 1e9)) GB). Is it really an empty stick and not a disk with your backup?" 'Yellow'
        if ((Read-Line 'If you are sure, type: large stick').Trim() -ne 'large stick') { Stop-Setup 'Nothing was changed.' }
    }
    Write-Say "   EVERYTHING on this stick is erased: $($stick.Holds)" 'Red'
    if ((Read-Line "To erase it, type its name exactly as shown: $($stick.Name)").Trim() -cne $stick.Name) { Stop-Setup 'That is not the name. Nothing was changed.' }
    return $stick
}

function Read-Full($Stream, [byte[]]$Buffer, [int]$Count) {
    $have = 0
    while ($have -lt $Count) {
        $n = $Stream.Read($Buffer, $have, $Count - $have)
        if ($n -le 0) { break }
        $have += $n
    }
    return $have
}

function Write-ImageToStream($Source, $Target, [string]$Sha256) {
    <#  Writes the file to the disk and reads it back.
        The first MiB, which makes a disk a disk for Windows, is written last. Until then the stick is empty to Windows,
        which therefore does not touch it while it is being checked, and a broken attempt cannot be started from.
        What is read from the file is counted into the checksum again, so a file changed after its check is noticed. #>
    $first = New-Object byte[] $script:MiB
    if ((Read-Full $Source $first $script:MiB) -ne $script:MiB) { Stop-Setup 'The CachyOS file is too short.' }
    $size = 4 * $script:MiB
    $whole = [System.Security.Cryptography.SHA256]::Create()
    $wrote = [System.Security.Cryptography.SHA256]::Create()
    $back = [System.Security.Cryptography.SHA256]::Create()
    try {
        [void]$whole.TransformBlock($first, 0, $first.Length, $null, 0)
        [void]$Target.Seek($script:MiB, 'Begin')
        $total = [double]$Source.Length
        $length = [long]0
        $buffer = New-Object byte[] $size
        while ($true) {
            $n = Read-Full $Source $buffer $size
            if ($n -eq 0) { break }
            [void]$whole.TransformBlock($buffer, 0, $n, $null, 0)
            $padded = [int]([math]::Ceiling($n / 4096) * 4096)   # a disk takes whole blocks only
            if ($padded -gt $n) { [Array]::Clear($buffer, $n, $padded - $n) }
            $Target.Write($buffer, 0, $padded)
            [void]$wrote.TransformBlock($buffer, 0, $padded, $null, 0)
            $length += $padded
            Write-Progress -Activity 'Writing the stick' -Status ('{0:n0} MB' -f ($length / 1e6)) -PercentComplete ([math]::Min(100, 100 * $length / $total))
        }
        $Target.Flush()
        Write-Progress -Activity 'Writing the stick' -Completed
        [void]$whole.TransformFinalBlock($first, 0, 0)
        if ([BitConverter]::ToString($whole.Hash).Replace('-', '') -ne $Sha256) { Stop-Setup 'The CachyOS file changed while it was being written. The stick is not usable. Start again with a fresh download.' }
        [void]$wrote.TransformFinalBlock($first, 0, 0)
        [void]$Target.Seek($script:MiB, 'Begin')
        $left = $length
        while ($left -gt 0) {
            $take = [int][math]::Min([long]$size, $left)
            if ((Read-Full $Target $buffer $take) -ne $take) { Stop-Setup 'The stick could not be read back to the end. Use another stick.' }
            [void]$back.TransformBlock($buffer, 0, $take, $null, 0)
            $left -= $take
            Write-Progress -Activity 'Reading the stick back and comparing' -Status ('{0:n0} MB left' -f ($left / 1e6)) -PercentComplete ([math]::Min(100, 100 * ($length - $left) / $length))
        }
        Write-Progress -Activity 'Reading the stick back and comparing' -Completed
        [void]$back.TransformFinalBlock($first, 0, 0)
        if ([BitConverter]::ToString($back.Hash) -ne [BitConverter]::ToString($wrote.Hash)) { Stop-Setup 'What the stick gives back is not what was written to it. The stick is faulty or not honest about its size. Use another one.' }
        [void]$Target.Seek(0, 'Begin')
        $Target.Write($first, 0, $first.Length)
        $Target.Flush()
        [void]$Target.Seek(0, 'Begin')
        $check = New-Object byte[] $script:MiB
        if ((Read-Full $Target $check $script:MiB) -ne $script:MiB -or [Convert]::ToBase64String($check) -cne [Convert]::ToBase64String($first)) {
            Stop-Setup 'The beginning of the stick could not be written correctly. Use another stick.'
        }
    } finally { $whole.Dispose(); $wrote.Dispose(); $back.Dispose() }
}

function Get-MountedFileSystem([int]$Number) {
    # The letters of this disk under which Windows has a file system open. A letter without one (an empty or a broken-off
    # stick gets that too) does not count: Windows lets such a disk be written.
    foreach ($d in @(Get-CimInstance Win32_DiskDrive | Where-Object { $_.Index -eq $Number })) {
        foreach ($p in @(Get-CimAssociatedInstance -InputObject $d -ResultClassName Win32_DiskPartition)) {
            foreach ($l in @(Get-CimAssociatedInstance -InputObject $p -ResultClassName Win32_LogicalDisk)) {
                if ($l.FileSystem -and $l.FileSystem -ne 'RAW') { [string]$l.DeviceID }
            }
        }
    }
}

function Write-Stick($Stick, $Plan) {
    if (-not (Test-FileSum $Plan.Path $Plan.Sha256)) { Stop-Setup 'The CachyOS file is not there or not whole any more. Go through step 5 again.' }
    Assert-SameStick $Stick
    $raw = Open-RawDisk $Stick.Number $false
    try { Assert-RawStick $raw $Stick } finally { $raw.Dispose() }
    Assert-SameStick $Stick
    # A stick without a partition table is called RAW. So is one after an attempt that broke off. There is nothing to clear
    # on it, and Clear-Disk would fail. But a file system can lie on it without a table; Windows then forbids the writing.
    if ([string](Get-Disk -Number $Stick.Number).PartitionStyle -ne 'RAW') {
        # Only takes the old partitions off the stick. It is given no permission to remove manufacturers' partitions.
        Clear-Disk -Number $Stick.Number -RemoveData -Confirm:$false
    } elseif (@(Get-MountedFileSystem $Stick.Number).Count) {
        Stop-Setup 'This stick has files on it but no partition table, so Windows does not let it be written directly. Nothing was changed. Take another stick. Or write this one with Rufus: README.md, Step 4.'
    }
    Assert-SameStick $Stick
    $raw = Open-RawDisk $Stick.Number $true
    $file = $null
    try {
        Assert-RawStick $raw $Stick
        $file = [System.IO.File]::Open($Plan.Path, 'Open', 'Read', 'Read')
        if ([uint64]$file.Length -gt $Stick.Size) { Stop-Setup 'The file does not fit on this stick.' }
        Write-ImageToStream $file $raw $Plan.Sha256
    } finally { if ($file) { $file.Dispose() }; $raw.Dispose() }
}

function Invoke-StepStick($Plan) {
    Write-Title 'Step 6 of 8: the USB stick'
    $state = Read-State
    if ($state.ContainsKey('stick') -and $state['stick'] -eq $Plan.Release) {
        Write-Say "A stick with CachyOS $($Plan.Release) was written and checked earlier." 'Green'
        if ($script:DryRun -or -not (Confirm-Yes 'Write a stick again?')) { return }
    }
    Write-Say 'The CachyOS file is written to a USB stick of 8 GB or more, from which the laptop then starts. Everything that is'
    Write-Say 'on the stick is erased. Pull out every other USB drive now, your backup disk above all.'
    if (-not (Confirm-Yes 'Is the stick plugged in, and every other USB drive pulled out?')) { Stop-Setup 'Nothing was changed.' }
    try { $stick = Select-Stick } catch {
        if (-not $script:DryRun) { throw }
        Write-Say "   (now it would stop with) $($_.Exception.Message)" 'DarkGray'
        Write-Say '   WOULD DO: erase the chosen stick, write CachyOS to it, read it back and compare' 'Magenta'
        return
    }
    Invoke-Change "erase the USB stick ""$($stick.Name)"", write CachyOS $($Plan.Release) to it, read it back and compare" {
        Write-Stick $stick $Plan
        Save-State 'stick' $Plan.Release
        Write-Say '   The stick is written, and what it gives back is what was written.' 'Green'
        Write-Say '   If Windows now offers to format the stick: say no. Windows cannot read it; that is right so.' 'Yellow'
    }
}

# ---------------------------------------------------------------- the storage mode

function Write-WayBackFile {
    # A file to double-click in Safe Mode. It takes one word out of the start settings and restarts.
    $file = Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'KOMET - back to normal start.cmd'
    $text = @(
        '@echo off'
        'rem Ends Safe Mode: removes the word "safeboot" from the start settings and restarts. Changes nothing else.'
        '"%SystemRoot%\System32\net.exe" session >nul 2>&1'
        'if errorlevel 1 ('
        '  "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "Start-Process -FilePath ''%~f0'' -Verb RunAs"'
        '  exit /b'
        ')'
        '"%SystemRoot%\System32\bcdedit.exe" /deletevalue {current} safeboot'
        'if errorlevel 1 ('
        '  echo It did not work, or Safe Mode was already ended. Restart, and see docs/TROUBLESHOOTING.md if it comes back.'
        '  pause'
        '  exit /b 1'
        ')'
        'echo Done. The laptop restarts now, as usual.'
        '"%SystemRoot%\System32\shutdown.exe" /r /t 5'
    )
    [System.IO.File]::WriteAllText($file, ($text -join "`r`n") + "`r`n", [System.Text.Encoding]::ASCII)
}

function Invoke-SafeModeFinish {
    Write-Title 'Safe Mode'
    Write-Say 'Windows is running in Safe Mode, which means that it started with the storage mode the laptop has now.'
    $mode = 'unknown'
    try { $mode = Get-StorageMode (Get-WindowsPlace).Disk } catch { Write-SetupLog 'in Safe Mode the disk could not be read' }
    if ($mode -eq 'AHCI') { Write-Say 'The disk is read as AHCI/NVMe. The change has worked.' 'Green' }
    elseif ($mode -eq 'RAID') { Write-Say 'The disk is still read as RAID: the BIOS setting was not changed or not saved. You can do step 7 again later.' 'Yellow' }
    Write-Say 'Now Windows is told to start normally again, and restarts.'
    if (-not (Confirm-Yes 'Do that?')) { Stop-Setup 'Nothing was changed. Windows keeps starting in Safe Mode until this is done.' }
    Invoke-Change 'bcdedit /deletevalue {current} safeboot, and restart' {
        Invoke-Native (Get-SystemTool 'bcdedit.exe') @('/deletevalue', '{current}', 'safeboot') | Out-Null
        Invoke-Native (Get-SystemTool 'shutdown.exe') @('/r', '/t', '5') | Out-Null
    }
}

function Invoke-StepStorage($Place) {
    # Gives back $true when the laptop is about to restart, so that nothing else is started.
    Write-Title 'Step 7 of 8: the storage mode'
    $mode = Get-StorageMode $Place.Disk
    if ($mode -eq 'AHCI') { Write-Say 'The storage mode is AHCI/NVMe already. Nothing to do.' 'Green'; return $false }
    if ($mode -ne 'RAID') { Stop-Setup 'The storage mode is not one this guide knows. Do not change it blindly; ask first.' }
    Write-Say 'Dell delivers this laptop with the disk behind Intel''s RAID mode (VMD). The CachyOS installer may not see the disk'
    Write-Say 'like that, so the mode is changed to AHCI/NVMe in the BIOS. Windows survives this only if it starts once in Safe'
    Write-Say 'Mode, where it loads every storage driver. So the order matters:'
    Write-Say '  a. This script tells Windows to start in Safe Mode next time, and restarts.'
    Write-Say '  b. While it restarts, press F2 again and again until the BIOS setup opens.'
    Write-Say '  c. Open Storage, find "SATA/NVMe Operation", change "RAID On" to "AHCI/NVMe", apply, and exit.'
    Write-Say '  d. Windows starts in Safe Mode: black corners, coarse picture. Sign in with your PASSWORD.'
    Write-Say '  e. Double-click "KOMET - back to normal start" on the desktop. It restarts as usual.'
    Write-Say '  f. Start this script again. It says whether it worked and goes on.'
    Write-Say 'If Windows does not start (blue screen, INACCESSIBLE BOOT DEVICE): press F2, set "RAID On" again. Windows is as before.' 'Yellow'
    Write-Say 'TAKE A PHOTO OF THIS PAGE NOW. You cannot see it during the restart.' 'Yellow'
    Assert-MainsPower
    Assert-NotLocked $Place.Letter
    if (Test-RestartWaiting) { Stop-Setup 'A Windows update is waiting for a restart. Restart first, then start this again.' }
    Write-Say ''
    Write-Say 'In Safe Mode the PIN, the fingerprint and the face often do not work; only the password does. Try it now: press'
    Write-Say 'Windows+L, choose "Sign-in options", then the key symbol, and sign in with your password. If there is no key symbol:'
    Write-Say 'Settings, Accounts, Sign-in options, turn off "For improved security, only allow Windows Hello sign-in", try again.'
    if (-not (Confirm-Yes 'Have you just signed in with your password, not the PIN?')) { Stop-Setup 'Do that first. Without the password you could be locked out in Safe Mode. Nothing was changed.' }
    if (-not (Confirm-Yes 'Do you have the photo, and is all your work saved? The laptop restarts right after this.')) { Stop-Setup 'Nothing was changed.' }
    Invoke-Change 'put "KOMET - back to normal start" on the desktop' { Write-WayBackFile }
    Invoke-Change 'bcdedit /set {current} safeboot minimal, and restart' {
        $bcd = Get-SystemTool 'bcdedit.exe'
        Assert-NotLocked $Place.Letter
        Invoke-Native $bcd @('/set', '{current}', 'safeboot', 'minimal') | Out-Null
        try { Invoke-Native (Get-SystemTool 'shutdown.exe') @('/r', '/t', '10') | Out-Null } catch {
            Invoke-Native $bcd @('/deletevalue', '{current}', 'safeboot') | Out-Null
            throw
        }
        Write-Say '   The laptop restarts in 10 seconds. PRESS F2 AGAIN AND AGAIN as soon as the screen goes dark.' 'Yellow'
    }
    return (-not $script:DryRun)
}

# ---------------------------------------------------------------- the last page

function Get-NextPage([string]$Release) {
    return @"
KOMET setup: what to press next
===============================
Windows is ready, and the stick with CachyOS $Release is written. Leave the charger in.

1. TURN SECURE BOOT OFF
   Restart. Press F2 again and again as soon as the screen goes dark. In the BIOS setup look for "Secure Boot" (it may be
   inside "Boot Configuration") and turn "Enable Secure Boot" off. Apply, exit.
   The stick does not start while Secure Boot is on.

2. START FROM THE STICK
   Plug the stick in. Restart. Press F12 again and again until the boot menu opens. Under the UEFI entries choose the USB
   stick. In the stick's own menu take the first entry.

3. INSTALL CACHYOS
   Open KOMET's page, github.com/noxwavez/Komet, on your phone and follow Step 7 screen by screen. In short:
     boot loader   Limine (on its own page, before the partitions)
     choose        Manual partitioning, and use ONLY the space marked as free
     file system   btrfs
     desktop       Plasma Desktop (KDE)
     NEVER choose  "Erase disk", "Replace a partition", "New Partition Table"
     never touch   the partition of type ntfs: that is Windows, with your files

4. AFTERWARDS
   Every start now shows a menu with CachyOS and Windows. In CachyOS go on with Step 8.
   If you paused BitLocker: docs/TROUBLESHOOTING.md, "BitLocker asks for its key", says when to turn it on again.

If something goes wrong: pull the stick out and restart. As long as you have not pressed Install in the CachyOS installer,
Windows starts as before. Then read docs/TROUBLESHOOTING.md.
"@
}

function Invoke-StepNext($Plan) {
    Write-Title 'Step 8 of 8: what to press next'
    $page = Get-NextPage $Plan.Release
    Write-Say $page 'White'
    Invoke-Change 'save this page as "KOMET - what to press next.txt" on the desktop' {
        $file = Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'KOMET - what to press next.txt'
        [System.IO.File]::WriteAllText($file, ($page -replace "`r?`n", "`r`n"), [System.Text.Encoding]::ASCII)
        Write-Say '   Saved. Take a photo of it too: the laptop cannot show it while it restarts.' 'Yellow'
    }
}

# ---------------------------------------------------------------- from the first page to the last

function Invoke-Setup([bool]$OnlyLook) {
    Write-Title 'KOMET setup, part 1: get this Windows laptop ready for CachyOS'
    Write-Say 'Windows stays. CachyOS, a Linux system, is put beside it, and at each start you choose one of the two.'
    Write-Say 'This script explains each step and does nothing until you type yes. Close it whenever you like and start it again.'
    if ($script:DryRun) { Write-Say 'This is a dry run: it only says what it would do.' 'Magenta' }
    Initialize-Folder
    if (Test-SafeMode) {
        if ($OnlyLook) { Write-Say 'Windows is in Safe Mode. Look again after a normal start.' 'Yellow'; return }
        Invoke-SafeModeFinish; return
    }
    Write-Title 'Looking at this laptop (nothing is changed)'
    $found = @(Get-Screening)
    Show-Screening $found
    if ($OnlyLook) { return }
    if (@($found | Where-Object { $_.Level -eq 'RED' }).Count) {
        if (-not $script:DryRun) { Stop-Setup 'Nothing was changed. The red lines say what to do.' }
    }
    if (-not (Confirm-Yes 'Have you read the lines above, and do you want to go on?')) { Stop-Setup 'Nothing was changed.' }
    if ((Read-State).ContainsKey('backup')) { Write-Title 'Step 1 of 8: your backup'; Write-Say 'You said earlier that your backup is made.' 'Green' } else { Invoke-StepBackup }
    $place = Get-WindowsPlace
    Invoke-StepBitLocker $place
    Invoke-StepHibernation
    Invoke-StepSpace (Get-WindowsPlace)
    $plan = Invoke-StepDownload
    Invoke-StepStick $plan
    if (Invoke-StepStorage (Get-WindowsPlace)) { return }
    Invoke-StepNext $plan
}

function Read-Mode {
    Write-Title 'KOMET setup, part 1'
    Write-Say '  1   Only look at this laptop and say whether it is suited. Changes nothing.'
    Write-Say '  2   Show every step and what it would do. Changes nothing.'
    Write-Say '  3   Go through the steps. Each is explained and asks first.'
    return (Read-Line 'Which one? 1, 2 or 3; Enter for 1').Trim()
}

if ($MyInvocation.InvocationName -ne '.') {
    $code = 0
    $asked = $false
    try {
        # 0 leaves the choice to Windows, which is best. Only a list without TLS 1.2 is added to.
        if ([int][Net.ServicePointManager]::SecurityProtocol -ne 0) { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 }
        if (-not (Test-Administrator)) { Stop-Setup 'This needs to run as administrator. Double-click 1-Prepare-Windows.cmd instead.' }
        $look = [bool]$CheckOnly
        if (-not $look -and -not $script:DryRun) {
            $asked = $true
            switch (Read-Mode) { '2' { $script:DryRun = $true } '3' { } default { $look = $true } }
        }
        Invoke-Setup $look
    } catch {
        $code = 1
        Write-Say ''
        Write-Say "STOPPED: $($_.Exception.Message)" 'Red'
        Write-SetupLog "stopped at line $($_.InvocationInfo.ScriptLineNumber)"
        Write-Say 'More help: docs/TROUBLESHOOTING.md on github.com/noxwavez/Komet.'
    }
    if ($asked) { [void](Read-Host 'Press Enter to close this window') }
    exit $code
}
