# Select status fields explicitly. Do not send key protectors or recovery secrets to stdout.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$volumes = foreach ($drive in 'C:','F:') {
    $v = Get-BitLockerVolume -MountPoint $drive
    [ordered]@{
        drive = $drive
        status = [string]$v.VolumeStatus
        percent = [int]$v.EncryptionPercentage
        protected = [string]$v.ProtectionStatus
        lock = [string]$v.LockStatus
        method = [string]$v.EncryptionMethod
    }
}
[ordered]@{vm=$env:COMPUTERNAME; utc=[DateTime]::UtcNow.ToString('o'); volumes=$volumes} |
    ConvertTo-Json -Depth 4 -Compress
