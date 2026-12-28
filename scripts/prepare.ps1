# Windows PowerShell, Azure Run Command, only on the fresh Terraform VMs.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$vm = $env:COMPUTERNAME
$meta = Invoke-RestMethod -Headers @{Metadata='true'} -Uri 'http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01' -TimeoutSec 10
$disks = @($meta.storageProfile.dataDisks)
if ($meta.name -ne $vm -or $vm -notin 'VM1','VM2','VM3' -or
    $meta.resourceGroupName -notmatch '^rg-nx-enc-[a-z0-9]{4,12}$' -or
    $meta.tags -notmatch 'purpose:nx-bitlocker-benchmark' -or
    $meta.storageProfile.osDisk.name -ne "os-$vm" -or $disks.Count -ne 1 -or
    $disks[0].name -ne "data-$vm" -or $disks[0].lun -ne '0' -or
    $disks[0].diskSizeGB -ne '128' -or $disks[0].caching -ne 'None') {
    throw 'Wrong lab or unexpected Azure inventory'
}
# Do not operate on a disk with an existing partition table or file system.
$disk = @(Get-Disk | Where-Object { !$_.IsBoot -and !$_.IsSystem -and $_.Size -eq 128GB })
if ($disk.Count -ne 1 -or $disk[0].PartitionStyle -ne 'RAW' -or
    $disk[0].IsReadOnly -or (Get-Volume -DriveLetter F -ErrorAction SilentlyContinue)) {
    throw 'Expected one new raw 128 GiB data disk and an available F drive'
}
$dir = New-Item -ItemType Directory -Path 'C:\nxbench'
$zip = Join-Path $dir.FullName 'diskspd.zip'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/microsoft/diskspd/releases/download/v2.3/DiskSpd.ZIP' -OutFile $zip -TimeoutSec 150
if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne '18609981E8B04B4F645F1FD182AD0541615FE71722DE36A9A933C54F747218A3') {
    throw 'Unexpected DiskSpd archive digest'
}
Expand-Archive -Path $zip -DestinationPath $dir.FullName
if ($disk[0].IsOffline) { Set-Disk -Number $disk[0].Number -IsOffline $false }
$part = Initialize-Disk -Number $disk[0].Number -PartitionStyle GPT -PassThru |
    New-Partition -UseMaximumSize -DriveLetter F
$vol = $part | Format-Volume -FileSystem NTFS -NewFileSystemLabel 'NXBENCH' -Confirm:$false
$feature = Install-WindowsFeature BitLocker -IncludeManagementTools -WarningAction SilentlyContinue
if (!$feature.Success -or $vol.FileSystemLabel -ne 'NXBENCH') { throw 'Preparation failed' }
[ordered]@{vm=$vm; ready=$true; restart=[string]$feature.RestartNeeded; fs=$vol.FileSystem} | ConvertTo-Json -Compress
