#requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.0.0' }
# The Windows script against stand-ins for Windows' storage commands: no disk of the computer it runs on is touched.
# In PowerShell 7 on Linux those commands do not exist; in Windows PowerShell they do and are replaced by the stand-ins.

BeforeAll {
    $script:Here = Split-Path -Parent $PSCommandPath
    if (-not $env:SystemDrive) { $env:SystemDrive = 'C:' }
    if (-not $env:SystemRoot) { $env:SystemRoot = '/win' }
    if (-not $env:ProgramData) { $env:ProgramData = [IO.Path]::GetTempPath() }
    . (Join-Path (Split-Path -Parent $Here) '1-Prepare-Windows.ps1')

    # Stand-ins with the parameters the script uses. A name the script gives wrongly fails here too.
    function Get-Partition { [CmdletBinding()] param($DriveLetter, $DiskNumber) }
    function Get-Disk { [CmdletBinding()] param($Number) }
    function Get-Volume { [CmdletBinding()] param($DriveLetter) }
    function Get-PhysicalDisk { [CmdletBinding()] param() }
    function Get-CimInstance { [CmdletBinding()] param($ClassName, $Namespace) }
    function Get-BitLockerVolume { [CmdletBinding()] param($MountPoint) }
    function Suspend-BitLocker { [CmdletBinding()] param($MountPoint, $RebootCount) }
    function Get-PartitionSupportedSize { [CmdletBinding()] param($DiskNumber, $PartitionNumber) }
    function Resize-Partition { [CmdletBinding(SupportsShouldProcess)] param($DiskNumber, $PartitionNumber, $Size) }
    function Repair-Volume { [CmdletBinding()] param($DriveLetter, [switch]$Scan) }
    function Clear-Disk { [CmdletBinding(SupportsShouldProcess)] param($Number, [switch]$RemoveData) }
    function Confirm-SecureBootUEFI { }

    function New-Laptop {
        # The laptop as the tests see it. A test changes one thing in it.
        $script:PC = @{
            Partition = [pscustomobject]@{ Guid = '{part-c}'; DiskNumber = 0; PartitionNumber = 3; Offset = 400MB; Size = [uint64](950 * 1GB); DriveLetter = 'C' }
            Disk      = [pscustomobject]@{ Number = 0; UniqueId = 'internal'; SerialNumber = 'S0'; FriendlyName = 'NVMe Inside'; Size = [uint64](953 * 1GB); BusType = 'RAID'
                PartitionStyle = 'GPT'; HealthStatus = 'Healthy'; LargestFreeExtent = [uint64]1MB; IsBoot = $true; IsSystem = $true; IsReadOnly = $false }
            Volume    = [pscustomobject]@{ SizeRemaining = [uint64](800 * 1GB); Size = [uint64](950 * 1GB); HealthStatus = 'Healthy'; FileSystemLabel = 'Windows' }
            SizeMin   = [uint64](150 * 1GB)
            Lock      = [pscustomobject]@{ VolumeStatus = 'FullyDecrypted'; ProtectionStatus = 'Off'; KeyProtector = @() }
            Mains     = $true
            Memory    = [uint64](127.7 * 1GB)
            CardName  = 'NVIDIA RTX 4000 Ada Generation Laptop GPU'
            CardGB    = 12.0
            Model     = 'Precision 7780'
            Sticks    = @()
            Media     = @{ 0 = 'Fixed hard disk media' }
            Reg       = @{ HibernateEnabled = 1; HiberbootEnabled = 1 }
        }
    }
    function New-StickDisk([int]$Number, [string]$Name = 'Maker Stick', [double]$GB = 32, [string]$Id = "usb$Number") {
        $script:PC.Media[$Number] = 'Removable Media'
        return [pscustomobject]@{ Number = $Number; UniqueId = $Id; SerialNumber = "S$Number"; FriendlyName = $Name; Size = [uint64]($GB * 1e9); BusType = 'USB'
            PartitionStyle = 'MBR'; HealthStatus = 'Healthy'; LargestFreeExtent = 0; IsBoot = $false; IsSystem = $false; IsReadOnly = $false }
    }
    function Get-ThrownText([scriptblock]$Do) { try { & $Do | Out-Null; return '' } catch { return $_.Exception.Message } }
}

Describe 'Prepare-Windows' {
    BeforeEach {
        New-Laptop
        $script:DryRun = $false
        $script:Folder = Join-Path $TestDrive ([guid]::NewGuid())
        New-Item -ItemType Directory $script:Folder | Out-Null
        $script:Said = New-Object System.Collections.Generic.List[string]
        $script:Answers = New-Object System.Collections.Generic.Queue[string]
        $script:Asked = New-Object System.Collections.Generic.List[string]

        Mock Write-Host { $script:Said.Add([string]$Object) }
        Mock Read-Host { $script:Asked.Add([string]$Prompt); if ($script:Answers.Count) { return $script:Answers.Dequeue() }; return '' }
        Mock Get-Partition {
            if ($null -ne $DriveLetter) { return $script:PC.Partition }
            return
        }
        Mock Get-Disk { $all = @($script:PC.Disk) + @($script:PC.Sticks); if ($null -ne $Number) { return $all | Where-Object { $_.Number -eq $Number } }; return $all }
        Mock Get-Volume { $script:PC.Volume }
        Mock Get-PhysicalDisk { [pscustomobject]@{ DeviceId = '0'; HealthStatus = 'Healthy' } }
        Mock Get-BitLockerVolume { $script:PC.Lock }
        Mock Suspend-BitLocker { $script:PC.Lock.ProtectionStatus = 'Off' }
        Mock Get-PartitionSupportedSize { [pscustomobject]@{ SizeMin = $script:PC.SizeMin; SizeMax = $script:PC.Partition.Size } }
        Mock Resize-Partition { $script:PC.Disk.LargestFreeExtent = $script:PC.Partition.Size - $Size; $script:PC.Partition.Size = $Size }
        Mock Repair-Volume { 'NoErrorsFound' }
        Mock Clear-Disk { }
        Mock Get-MountedFileSystem { }
        Mock Confirm-SecureBootUEFI { $true }
        Mock Test-RestartWaiting { $false }
        Mock Get-StartType { 'UEFI' }
        Mock Test-MainsPower { $script:PC.Mains }
        Mock Test-Internet { $true }
        Mock Test-SafeMode { $false }
        Mock Get-RegistryValue { $script:PC.Reg[$Name] }
        Mock Get-CardList { if ($script:PC.CardName) { [pscustomobject]@{ Name = $script:PC.CardName; GB = $script:PC.CardGB } } }
        Mock Invoke-Native { if ($Arguments -contains 'off') { $script:PC.Reg['HibernateEnabled'] = 0 } }
        Mock Get-CimInstance {
            switch ($ClassName) {
                'Win32_ComputerSystem' { [pscustomobject]@{ Manufacturer = 'Dell Inc.'; Model = $script:PC.Model; TotalPhysicalMemory = $script:PC.Memory } }
                'Win32_Processor' { [pscustomobject]@{ Name = '13th Gen Intel(R) Core(TM) i9-13950HX' } }
                'Win32_OperatingSystem' { [pscustomobject]@{ Caption = 'Microsoft Windows 11 Pro'; BuildNumber = '26300' } }
                'Win32_DiskDrive' { foreach ($k in $script:PC.Media.Keys) { [pscustomobject]@{ Index = $k; MediaType = $script:PC.Media[$k] } } }
            }
        }
    }

    Context 'the screening' {
        It 'finds nothing red on the laptop this was made for' { @(Get-Screening | Where-Object Level -EQ 'RED').Count | Should -Be 0 }
        It 'warns about another model and does not stop' { $script:PC.Model = 'XPS'; (Get-Screening | Where-Object What -EQ 'Laptop').Level | Should -Be 'YELLOW' }
        It 'stops at too little memory' { $script:PC.Memory = [uint64](31.7 * 1GB); (Get-Screening | Where-Object What -EQ 'Memory').Level | Should -Be 'RED' }
        It 'stops at too little card memory' { $script:PC.CardGB = 8.0; (Get-Screening | Where-Object What -EQ 'Graphics card').Level | Should -Be 'RED' }
        It 'stops without an NVIDIA card' { $script:PC.CardName = $null; (Get-Screening | Where-Object What -EQ 'Graphics card').Level | Should -Be 'RED' }
        It 'stops at a disk that is too small' { $script:PC.Disk.Size = [uint64](238 * 1GB); (Get-Screening | Where-Object What -EQ 'Disk').Level | Should -Be 'RED' }
        It 'stops at a disk that is not GPT' { $script:PC.Disk.PartitionStyle = 'MBR'; (Get-Screening | Where-Object What -EQ 'Disk').Level | Should -Be 'RED' }
        It 'stops at a disk that reports trouble' { $script:PC.Disk.HealthStatus = 'Warning'; (Get-Screening | Where-Object What -EQ 'Disk health').Level | Should -Be 'RED' }
        It 'stops at no free space' { $script:PC.Volume.SizeRemaining = [uint64](40 * 1GB); (Get-Screening | Where-Object What -EQ 'Space').Level | Should -Be 'RED' }
        It 'stops while BitLocker is encrypting' { $script:PC.Lock.VolumeStatus = 'EncryptionInProgress'; (Get-Screening | Where-Object What -EQ 'BitLocker').Level | Should -Be 'RED' }
        It 'stops when BitLocker cannot be read, rather than calling it off' {
            Mock Get-BitLockerVolume { throw 'no' }
            (Get-Screening | Where-Object What -EQ 'BitLocker').Level | Should -Be 'RED'
        }
        It 'is never green about a question the laptop does not answer' {
            Mock Get-CimInstance { throw 'no' }
            @(Get-Screening | Where-Object { $_.Level -eq 'GREEN' -and $_.What -in @('Laptop', 'Processor', 'Memory', 'Windows') }).Count | Should -Be 0
        }
        It 'changes nothing when only looking' {
            Mock Invoke-Change { throw 'a change' }
            Mock Save-State { throw 'a change' }
            Mock Initialize-Folder { }
            Invoke-Setup $true
            $script:Asked.Count | Should -Be 0
        }
    }

    Context 'what counts as a yes' {
        It 'takes the word yes' { $script:Answers.Enqueue('yes'); Confirm-Yes 'q' | Should -BeTrue }
        It 'takes nothing else' { foreach ($a in '', 'y', 'ok', 'yes please', 'no', '1') { $script:Answers.Enqueue($a); Confirm-Yes 'q' | Should -BeFalse } }
    }

    Context 'BitLocker' {
        BeforeEach {
            $script:PC.Lock = [pscustomobject]@{ VolumeStatus = 'FullyEncrypted'; ProtectionStatus = 'On'
                KeyProtector = @([pscustomobject]@{ KeyProtectorType = 'RecoveryPassword'; KeyProtectorId = '{1A2B3C4D-0000-0000-0000-000000000000}'; RecoveryPassword = '111111-222222-SECRET' }) }
        }
        It 'pauses it until it is resumed, once the right key was shown to be kept elsewhere' {
            foreach ($a in '1a2b3c4d', 'yes', 'yes') { $script:Answers.Enqueue($a) }
            Invoke-StepBitLocker (Get-WindowsPlace)
            Should -Invoke Suspend-BitLocker -Times 1 -Exactly -ParameterFilter { $RebootCount -eq 0 -and $MountPoint -eq 'C:' }
        }
        It 'does not pause it when the ID is another computer''s' {
            foreach ($a in 'FFFFFFFF', '1a2b', '') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Invoke-StepBitLocker (Get-WindowsPlace) } | Should -Match 'could not be matched'
            Should -Invoke Suspend-BitLocker -Times 0
        }
        It 'does not go on without any recovery key' {
            $script:PC.Lock.KeyProtector = @()
            Get-ThrownText { Invoke-StepBitLocker (Get-WindowsPlace) } | Should -Match 'no recovery key'
            Should -Invoke Suspend-BitLocker -Times 0
        }
        It 'never shows or keeps the recovery key, the ID or what was typed' {
            foreach ($a in '1a2b3c4d', 'yes', 'yes') { $script:Answers.Enqueue($a) }
            Invoke-StepBitLocker (Get-WindowsPlace)
            $kept = (Get-ChildItem $script:Folder | Get-Content -Raw) -join ''
            ($kept + ($script:Said -join '')) | Should -Not -Match 'SECRET|1A2B3C4D'
        }
        It 'stops when Windows says it is still on afterwards' {
            Mock Suspend-BitLocker { }
            foreach ($a in '1a2b3c4d', 'yes', 'yes') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Invoke-StepBitLocker (Get-WindowsPlace) } | Should -Match 'still on'
        }
        It 'keeps C: as it is while protection is on' {
            Get-ThrownText { Invoke-StepSpace (Get-WindowsPlace) } | Should -Match 'BitLocker'
            Should -Invoke Resize-Partition -Times 0
        }
        It 'does not set Safe Mode while protection is on' {
            Get-ThrownText { Invoke-StepStorage (Get-WindowsPlace) } | Should -Match 'BitLocker'
            Should -Invoke Invoke-Native -Times 0
        }
    }

    Context 'making C: smaller' {
        It 'gives up what was asked for, on that one partition' {
            foreach ($a in '', 'yes') { $script:Answers.Enqueue($a) }
            Invoke-StepSpace (Get-WindowsPlace)
            Should -Invoke Resize-Partition -Times 1 -Exactly -ParameterFilter { $DiskNumber -eq 0 -and $PartitionNumber -eq 3 -and $Size -eq 550GB }
        }
        It 'does nothing without a yes' {
            foreach ($a in '300', 'y') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Invoke-StepSpace (Get-WindowsPlace) } | Should -Match 'Nothing was changed'
            Should -Invoke Resize-Partition -Times 0
        }
        It 'does not take an amount outside the limits' {
            foreach ($a in '50', '-400', '9999', '4e2', 'all') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Invoke-StepSpace (Get-WindowsPlace) } | Should -Match 'No usable number'
            Should -Invoke Resize-Partition -Times 0
        }
        It 'explains what to do when Windows cannot shrink that far' {
            $script:PC.SizeMin = [uint64](900 * 1GB)
            Get-ThrownText { Invoke-StepSpace (Get-WindowsPlace) } | Should -Match 'not enough space'
            ($script:Said -join ' ') | Should -Match 'event 259'
            Should -Invoke Resize-Partition -Times 0
        }
        It 'keeps space free for Windows itself' { $script:PC.Volume.SizeRemaining = [uint64](300 * 1GB); (Get-ShrinkPlan (Get-WindowsPlace) 260).Ok | Should -BeFalse }
        It 'changes nothing when the disk is another one at the last moment' {
            foreach ($a in '', 'yes') { $script:Answers.Enqueue($a) }
            Mock Repair-Volume { $script:PC.Disk = $script:PC.Disk.PSObject.Copy(); $script:PC.Disk.UniqueId = 'another'; 'NoErrorsFound' }
            Get-ThrownText { Invoke-StepSpace (Get-WindowsPlace) } | Should -Match 'not the one'
            Should -Invoke Resize-Partition -Times 0
        }
        It 'changes nothing when the file system has errors' {
            Mock Repair-Volume { 'ErrorsFound' }
            foreach ($a in '', 'yes') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Invoke-StepSpace (Get-WindowsPlace) } | Should -Match 'chkdsk'
            Should -Invoke Resize-Partition -Times 0
        }
        It 'changes nothing on battery' {
            $script:PC.Mains = $false
            Get-ThrownText { Invoke-StepSpace (Get-WindowsPlace) } | Should -Match 'battery'
            Should -Invoke Resize-Partition -Times 0
        }
        It 'does not shrink a second time when started again' {
            foreach ($a in '', 'yes') { $script:Answers.Enqueue($a) }
            Invoke-StepSpace (Get-WindowsPlace)
            Invoke-StepSpace (Get-WindowsPlace)
            Should -Invoke Resize-Partition -Times 1 -Exactly
        }
        It 'stops when Windows fails, and says nothing about success' {
            Mock Resize-Partition { throw 'The size is not supported' }
            foreach ($a in '', 'yes') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Invoke-StepSpace (Get-WindowsPlace) } | Should -Match 'not supported'
            ($script:Said -join ' ') | Should -Not -Match 'Done\.'
        }
    }

    Context 'the CachyOS file' {
        BeforeEach {
            $script:Good = 'a' * 64
            Mock Get-WebText {
                if ($Uri -match 'sha256$') { return "$script:Good  cachyos-desktop-linux-270101.iso`n" }
                return '<a href="../">x</a><a href="260628/">a</a><a href="270101/">b</a><a href="261123/">c</a>'
            }
        }
        It 'takes the newest release from the official place' {
            $p = Get-IsoPlan
            $p.Release | Should -Be '270101'
            $p.Url | Should -Be 'https://iso.cachyos.org/desktop/270101/cachyos-desktop-linux-270101.iso'
        }
        It 'stops when the two servers disagree' {
            Mock Get-WebText { "$('b' * 64)  cachyos-desktop-linux-270101.iso" } -ParameterFilter { $Uri -match 'mirror.*sha256$' }
            Get-ThrownText { Get-IsoPlan } | Should -Match 'different checksums'
        }
        It 'stops when a known release has another checksum' {
            Mock Get-WebText { '<a href="261123/">c</a>' } -ParameterFilter { $Uri -notmatch 'sha256$' }
            Mock Get-WebText { "$('b' * 64)  cachyos-desktop-linux-261123.iso" } -ParameterFilter { $Uri -match 'sha256$' }
            Get-ThrownText { Get-IsoPlan } | Should -Match 'not the one these setup files know'
        }
        It 'does not take a web page for a checksum' { Get-ThrownText { Read-ChecksumText '<html>Sign in</html>' 'x.iso' } | Should -Match 'could not be read' }
        It 'does not take the checksum of another file' { Get-ThrownText { Read-ChecksumText "$('a' * 64)  other.iso" 'x.iso' } | Should -Match 'could not be read' }
        It 'deletes a finished download whose checksum is wrong' {
            $curl = Join-Path $TestDrive 'curl-stand-in.ps1'
            Set-Content $curl 'for ($i = 0; $i -lt $args.Count; $i++) { if ($args[$i] -eq "--output") { Set-Content $args[$i + 1] "wrong" } }; $global:LASTEXITCODE = 0'
            Mock Get-SystemTool { $curl }
            $script:Answers.Enqueue('yes')
            Get-ThrownText { Invoke-StepDownload } | Should -Match 'checksum is wrong'
            @(Get-ChildItem $script:Folder -Filter '*.iso*').Count | Should -Be 0
        }
        It 'keeps a broken download to go on with' {
            $curl = Join-Path $TestDrive 'curl-breaks.ps1'
            Set-Content $curl 'for ($i = 0; $i -lt $args.Count; $i++) { if ($args[$i] -eq "--output") { Set-Content $args[$i + 1] "half" } }; $global:LASTEXITCODE = 18'
            Mock Get-SystemTool { $curl }
            $script:Answers.Enqueue('yes')
            Get-ThrownText { Invoke-StepDownload } | Should -Match 'goes on from there'
            @(Get-ChildItem $script:Folder -Filter '*.part').Count | Should -Be 1
            @(Get-ChildItem $script:Folder -Filter '*.iso').Count | Should -Be 0
        }
    }

    Context 'choosing the stick' {
        It 'offers a removable USB stick' { $script:PC.Sticks = @(New-StickDisk 1); @(Get-StickList).Count | Should -Be 1 }
        It 'does not offer the internal disk, even when it says it is a removable USB disk' {
            $script:PC.Disk.BusType = 'USB'; $script:PC.Disk.IsBoot = $false; $script:PC.Disk.IsSystem = $false; $script:PC.Media[0] = 'Removable Media'
            @(Get-StickList).Count | Should -Be 0
        }
        It 'does not offer a second disk with the internal one''s identity' { $script:PC.Sticks = @(New-StickDisk 1 -Id 'internal'); @(Get-StickList).Count | Should -Be 0 }
        It 'does not offer a USB disk that is not removable' { $script:PC.Sticks = @(New-StickDisk 1); $script:PC.Media[1] = 'External hard disk media'; @(Get-StickList).Count | Should -Be 0 }
        It 'does not offer a disk Windows starts from' { $s = New-StickDisk 1; $s.IsSystem = $true; $script:PC.Sticks = @($s); @(Get-StickList).Count | Should -Be 0 }
        It 'does not offer a removable disk that is not USB' { $s = New-StickDisk 1; $s.BusType = 'NVMe'; $script:PC.Sticks = @($s); @(Get-StickList).Count | Should -Be 0 }
        It 'does not offer a stick that is too small' { $script:PC.Sticks = @(New-StickDisk 1 -GB 4); @(Get-StickList).Count | Should -Be 0 }
        It 'wants the name typed exactly' {
            $script:PC.Sticks = @(New-StickDisk 1)
            foreach ($a in '1', 'maker stick') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Select-Stick } | Should -Match 'not the name'
        }
        It 'does not take the internal disk''s number' {
            $script:PC.Sticks = @(New-StickDisk 1); $script:Answers.Enqueue('0')
            Get-ThrownText { Select-Stick } | Should -Match 'not one of the numbers'
        }
        It 'stops when two sticks have one name' {
            $script:PC.Sticks = @((New-StickDisk 1), (New-StickDisk 2))
            Get-ThrownText { Select-Stick } | Should -Match 'Two sticks'
        }
        It 'tells two sticks of different names apart' {
            $script:PC.Sticks = @((New-StickDisk 1), (New-StickDisk 2 'Other Stick'))
            foreach ($a in '2', 'Other Stick') { $script:Answers.Enqueue($a) }
            (Select-Stick).Number | Should -Be 2
        }
        It 'asks once more for a very large one' {
            $script:PC.Sticks = @(New-StickDisk 1 -GB 2000)
            foreach ($a in '1', 'yes', 'Maker Stick') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Select-Stick } | Should -Match 'Nothing was changed'
        }
    }

    Context 'writing the stick' {
        BeforeEach {
            $script:PC.Sticks = @(New-StickDisk 1 -GB 8)
            $script:Stick = @(Get-StickList)[0]
            $script:Iso = Join-Path $script:Folder 'x.iso'
            $script:Bytes = New-Object byte[] (9MB + 1234)
            (New-Object Random 7).NextBytes($script:Bytes)
            [IO.File]::WriteAllBytes($script:Iso, $script:Bytes)
            $script:Plan = [pscustomobject]@{ Path = $script:Iso; Sha256 = (Get-FileHash $script:Iso).Hash; Release = '270101'; Name = 'x.iso' }
            $script:Raw = [pscustomobject]@{ BusType = 7; Removable = $true; Size = [uint64]8e9 }
            $script:Raw | Add-Member ScriptMethod Dispose { }
            Mock Open-RawDisk { $script:Raw }
        }
        It 'writes every byte, and the beginning last' {
            $m = New-Object IO.MemoryStream; $m.SetLength(16MB)
            $f = [IO.File]::OpenRead($script:Iso)
            Write-ImageToStream $f $m $script:Plan.Sha256
            $f.Dispose()
            $got = New-Object byte[] $script:Bytes.Length
            [void]$m.Seek(0, 'Begin'); [void]$m.Read($got, 0, $got.Length)
            [Convert]::ToBase64String($got) -ceq [Convert]::ToBase64String($script:Bytes) | Should -BeTrue
        }
        It 'leaves a stick that cannot be started from when the file is not the checked one' {
            $m = New-Object IO.MemoryStream; $m.SetLength(16MB)
            $f = [IO.File]::OpenRead($script:Iso)
            Get-ThrownText { Write-ImageToStream $f $m ('0' * 64) } | Should -Match 'changed while'
            $f.Dispose()
            $start = New-Object byte[] 1MB
            [void]$m.Seek(0, 'Begin'); [void]$m.Read($start, 0, 1MB)
            @($start | Where-Object { $_ -ne 0 } | Select-Object -First 1).Count | Should -Be 0
        }
        It 'notices a stick that gives back something else' {
            Add-Type -TypeDefinition 'public class LyingStick : System.IO.MemoryStream { public override int Read(byte[] b, int o, int c) { int n = base.Read(b, o, c); if (n > 0) b[o] ^= 1; return n; } }' -ErrorAction SilentlyContinue
            $m = New-Object LyingStick; $m.SetLength(16MB)
            $f = [IO.File]::OpenRead($script:Iso)
            Get-ThrownText { Write-ImageToStream $f $m $script:Plan.Sha256 } | Should -Match 'not what was written'
            $f.Dispose()
        }
        It 'erases nothing when the stick was pulled out' {
            $script:PC.Sticks = @()
            Get-ThrownText { Write-Stick $script:Stick $script:Plan } | Should -Match 'pulled out'
            Should -Invoke Clear-Disk -Times 0
        }
        It 'erases nothing when another stick sits at the same number' {
            $script:PC.Sticks = @(New-StickDisk 1 -GB 8 -Id 'stranger')
            Get-ThrownText { Write-Stick $script:Stick $script:Plan } | Should -Match 'not the one you chose'
            Should -Invoke Clear-Disk -Times 0
        }
        It 'clears a stick with a partition table before it writes' {
            Mock Write-ImageToStream { }
            Write-Stick $script:Stick $script:Plan
            Should -Invoke Clear-Disk -Times 1 -Exactly
            Should -Invoke Write-ImageToStream -Times 1 -Exactly
        }
        It 'writes a stick again that a broken-off attempt left without a partition table' {
            Mock Write-ImageToStream { }
            Mock Clear-Disk { throw 'The disk has not been initialized.' }
            $script:PC.Sticks[0].PartitionStyle = 'RAW'
            Write-Stick $script:Stick $script:Plan
            Should -Invoke Clear-Disk -Times 0
            Should -Invoke Write-ImageToStream -Times 1 -Exactly
        }
        It 'refuses a stick with files on it and no partition table, because Windows would deny the writing halfway' {
            Mock Write-ImageToStream { }
            Mock Get-MountedFileSystem { 'E:' }
            $script:PC.Sticks[0].PartitionStyle = 'RAW'
            Get-ThrownText { Write-Stick $script:Stick $script:Plan } | Should -Match 'no partition table.*another stick'
            Should -Invoke Clear-Disk -Times 0
            Should -Invoke Write-ImageToStream -Times 0
        }
        It 'writes nothing when the stick is swapped after it was erased' {
            Mock Write-ImageToStream { }
            Mock Clear-Disk { $script:PC.Sticks = @() }
            Get-ThrownText { Write-Stick $script:Stick $script:Plan } | Should -Match 'pulled out'
            Should -Invoke Write-ImageToStream -Times 0
        }
        It 'erases nothing when the opened disk is not a removable USB disk of that size' {
            foreach ($wrong in @{ BusType = 17 }, @{ Removable = $false }, @{ Size = [uint64]1e12 }) {
                $script:Raw.BusType = 7; $script:Raw.Removable = $true; $script:Raw.Size = [uint64]8e9
                foreach ($k in $wrong.Keys) { $script:Raw.$k = $wrong[$k] }
                Get-ThrownText { Write-Stick $script:Stick $script:Plan } | Should -Match 'not the USB stick'
            }
            Should -Invoke Clear-Disk -Times 0
        }
        It 'erases nothing when the file is damaged by now' {
            Set-Content $script:Iso 'damaged'
            Get-ThrownText { Write-Stick $script:Stick $script:Plan } | Should -Match 'not whole'
            Should -Invoke Clear-Disk -Times 0
        }
    }

    Context 'the storage mode' {
        It 'does nothing when it is AHCI already' {
            $script:PC.Disk.BusType = 'NVMe'
            Invoke-StepStorage (Get-WindowsPlace) | Should -BeFalse
            Should -Invoke Invoke-Native -Times 0
        }
        It 'does not set Safe Mode before the password was tried' {
            Get-ThrownText { Invoke-StepStorage (Get-WindowsPlace) } | Should -Match 'password'
            Should -Invoke Invoke-Native -Times 0
        }
        It 'sets Safe Mode, then restarts' {
            Mock Write-WayBackFile { }
            foreach ($a in 'yes', 'yes') { $script:Answers.Enqueue($a) }
            Invoke-StepStorage (Get-WindowsPlace) | Should -BeTrue
            Should -Invoke Invoke-Native -Times 1 -Exactly -ParameterFilter { ($Arguments -join ' ') -eq '/set {current} safeboot minimal' }
            Should -Invoke Invoke-Native -Times 1 -Exactly -ParameterFilter { $Arguments -contains '/r' }
        }
        It 'takes Safe Mode away again when the restart fails' {
            Mock Write-WayBackFile { }
            Mock Invoke-Native { throw 'no restart' } -ParameterFilter { $Arguments -contains '/r' }
            foreach ($a in 'yes', 'yes') { $script:Answers.Enqueue($a) }
            Get-ThrownText { Invoke-StepStorage (Get-WindowsPlace) } | Should -Match 'no restart'
            Should -Invoke Invoke-Native -Times 1 -Exactly -ParameterFilter { $Arguments -contains '/deletevalue' }
        }
        It 'does only the way back in Safe Mode' {
            Mock Test-SafeMode { $true }
            Mock Initialize-Folder { }
            Mock Get-Screening { throw 'not in Safe Mode' }
            $script:Answers.Enqueue('yes')
            Invoke-Setup $false
            Should -Invoke Invoke-Native -Times 1 -Exactly -ParameterFilter { $Arguments -contains '/deletevalue' }
        }
    }

    Context 'from the first page to the last' {
        BeforeEach {
            Mock Initialize-Folder { }
            Mock Write-Stick { }
            Mock Invoke-StepNext { }
            $script:IsoFile = Join-Path $script:Folder 'x.iso'
            Set-Content $script:IsoFile 'iso'
            Mock Get-IsoPlan { [pscustomobject]@{ Release = '270101'; Name = 'x.iso'; Url = 'https://x'; Path = $script:IsoFile; Sha256 = (Get-FileHash $script:IsoFile).Hash } }
            $script:PC.Disk.BusType = 'NVMe'
            $script:PC.Sticks = @(New-StickDisk 1)
        }
        It 'changes nothing in a dry run, whatever it goes through' {
            foreach ($mode in 'RAID', 'NVMe') {
                $script:DryRun = $true
                $script:PC.Disk.BusType = $mode
                $script:PC.Lock = [pscustomobject]@{ VolumeStatus = 'FullyEncrypted'; ProtectionStatus = 'On'; KeyProtector = @([pscustomobject]@{ KeyProtectorType = 'RecoveryPassword'; KeyProtectorId = '{1A2B3C4D-0}' }) }
                Mock Get-IsoPlan { [pscustomobject]@{ Release = '270101'; Name = 'y.iso'; Url = 'https://x'; Path = (Join-Path $script:Folder 'y.iso'); Sha256 = 'x' } }
                Invoke-Setup $false
            }
            foreach ($c in 'Suspend-BitLocker', 'Resize-Partition', 'Clear-Disk', 'Write-Stick', 'Invoke-Native') { Should -Invoke $c -Times 0 }
            @(Get-ChildItem $script:Folder | Where-Object Name -NE 'x.iso').Count | Should -Be 0
            $script:Asked.Count | Should -Be 0
            @($script:Said | Where-Object { $_ -match 'WOULD DO' }).Count | Should -BeGreaterThan 8
        }
        It 'does not go past a red line' {
            $script:PC.Memory = [uint64](16 * 1GB)
            foreach ($i in 1..20) { $script:Answers.Enqueue('yes') }
            Get-ThrownText { Invoke-Setup $false } | Should -Match 'red lines'
            Should -Invoke Resize-Partition -Times 0
        }
        It 'goes on after an interruption without doing a finished step again' {
            foreach ($a in 'yes', 'yes', 'yes', '', 'yes', 'no') { $script:Answers.Enqueue($a) }   # stops at the stick
            Get-ThrownText { Invoke-Setup $false } | Should -Match 'Nothing was changed'
            foreach ($a in 'yes', 'yes', '1', 'Maker Stick') { $script:Answers.Enqueue($a) }
            Invoke-Setup $false
            Should -Invoke Resize-Partition -Times 1 -Exactly
            Should -Invoke Write-Stick -Times 1 -Exactly
            Should -Invoke Invoke-StepNext -Times 1 -Exactly
        }
        It 'does nothing at all when every question is answered with Enter' {
            Get-ThrownText { Invoke-Setup $false } | Should -Match 'Nothing was changed'
            foreach ($c in 'Resize-Partition', 'Write-Stick', 'Invoke-Native') { Should -Invoke $c -Times 0 }
        }
    }

    Context 'the text of the script' {
        BeforeAll { $script:Text = Get-Content (Join-Path (Split-Path -Parent $script:Here) '1-Prepare-Windows.ps1') -Raw }
        It 'has no command that deletes or formats a partition, and no force' {
            $script:Text | Should -Not -Match '(?i)Remove-Partition|Format-Volume|Initialize-Disk|New-Partition|diskpart(?!ition)|-RemoveOEM|Clear-Disk[^\r\n]*-Force|Disable-BitLocker'
        }
        It 'changes a disk in two places only' { @([regex]::Matches($script:Text, '(?m)^\s*(Resize-Partition|Clear-Disk) ')).Count | Should -Be 2 }
        It 'is plain ASCII, which Windows PowerShell reads the same everywhere' { $script:Text | Should -Not -Match '[^\x00-\x7F]' }
        It 'keeps secrets out of the last page' { Get-NextPage '270101' | Should -Not -Match '\d{6}-\d{6}' }
    }
}
