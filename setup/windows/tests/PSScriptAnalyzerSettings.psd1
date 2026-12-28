# The checks for the Windows script. It must run in the PowerShell that Windows 11 already has, which is 5.1.
@{
    IncludeRules = @('*')
    ExcludeRules = @(
        'PSAvoidUsingWriteHost'                        # it talks to a person at a window; nothing reads its output
        'PSUseShouldProcessForStateChangingFunctions'  # -WhatIf has one door, Invoke-Change; the tests hold it to that
        'PSUseBOMForUnicodeEncodedFile'                # the file is plain ASCII
        'PSAvoidUsingPositionalParameters'             # the script's own two-word helpers read better without names
    )
    Rules = @{
        PSUseCompatibleSyntax   = @{ Enable = $true; TargetVersions = @('5.1') }
        PSUseCompatibleCommands = @{ Enable = $true; TargetProfiles = @('win-48_x64_10.0.17763.0_5.1.17763.316_x64_4.0.30319.42000_framework') }
        PSUseCompatibleTypes    = @{ Enable = $true; TargetProfiles = @('win-48_x64_10.0.17763.0_5.1.17763.316_x64_4.0.30319.42000_framework') }
    }
}
