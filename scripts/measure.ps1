# Windows PowerShell 5.1, run via Azure Run Command on the disposable lab VMs.
# Only the summary goes to stdout. Keep DiskSpd XML and stderr on this VM.
param([ValidateSet('Check','Measure')][string]$Mode = 'Measure')
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-StrictMode -Version 2.0
$vm = $env:COMPUTERNAME.ToUpperInvariant()
if ($vm -notin 'VM1','VM2','VM3' -or $env:SystemDrive -ne 'C:') {
    throw 'Expected VM1, VM2 or VM3 with Windows on C:'
}
$tool = 'C:\nxbench\amd64\diskspd.exe'
if (-not (Test-Path -LiteralPath $tool -PathType Leaf)) { throw 'DiskSpd missing' }
$drives = @{os = 'C:'; data = 'F:'}
$encryptedRoles = @{VM1 = @(); VM2 = @('os'); VM3 = @('os','data')}

function Get-VerifiedEncryption {
    $state = @{}
    foreach ($role in 'os','data') {
        $drive = $drives[$role]
        $v = Get-BitLockerVolume -MountPoint $drive
        $expected = $role -in $encryptedRoles[$vm]
        $on = $v.VolumeStatus -eq 'FullyEncrypted' -and $v.ProtectionStatus -eq 'On' -and
            [string]$v.EncryptionMethod -match '^(Xts)?Aes(128|256)$' -and $v.EncryptionPercentage -eq 100
        $off = $v.VolumeStatus -eq 'FullyDecrypted' -and $v.ProtectionStatus -eq 'Off' -and
            $v.EncryptionPercentage -eq 0
        if ($v.MountPoint -ne $drive -or $v.LockStatus -ne 'Unlocked' -or
            ($expected -and !$on) -or (!$expected -and !$off)) {
            throw "$vm $drive failed BitLocker check ($($v.VolumeStatus), $($v.ProtectionStatus), $($v.LockStatus), $($v.EncryptionMethod))"
        }
        $state[$role] = if ($on) { [string]$v.EncryptionMethod } else { 'Off' }
    }
    return $state
}

$state = Get-VerifiedEncryption
if ((Get-Partition -DriveLetter C).DiskNumber -eq (Get-Partition -DriveLetter F).DiskNumber) {
    throw 'C: and F: must be on different disks'
}
if ($Mode -eq 'Check') {
    [ordered]@{vm = $vm; os = $state.os; data = $state.data} | ConvertTo-Json -Compress
    return
}
$run = [guid]::NewGuid().ToString('N')
$archive = New-Item -ItemType Directory -Path "C:\nxbench\run-$run"
$paths = @{}
$profiles = @{
    rr = @('-b4K','-r','-o1','-w0')
    rw = @('-b4K','-r','-o1','-w100')
    sr = @('-b1M','-s','-o4','-w0')
    sw = @('-b1M','-s','-o4','-w100')
}
$rows = [System.Collections.Generic.List[object]]::new()
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    # CreateNew refuses to overwrite an existing file. Fill the entire range
    # before reads to avoid measuring unallocated or zero-filled extents.
    $buffer = [byte[]]::new(1MB)
    foreach ($role in 'os','data') {
        $drive = $drives[$role]
        if ((Get-Volume -DriveLetter $drive[0]).SizeRemaining -lt 3GB) {
            throw "Insufficient free space on $drive"
        }
        $path = "$drive\nxbench-$run.dat"
        $stream = [IO.File]::Open($path, 'CreateNew', 'Write', 'None')
        try {
            $paths[$role] = $path
            for ($n = 0; $n -lt 1024; $n++) {
                $rng.GetBytes($buffer)
                $stream.Write($buffer, 0, $buffer.Length)
            }
            $stream.Flush($true)
        } finally { $stream.Dispose() }
    }

    $started = [DateTime]::UtcNow.ToString('o')
    # Rotate workloads and alternate the first disk. Never run two jobs at once.
    $orders = 'rr rw sr sw','sw sr rw rr','sr sw rr rw'
    foreach ($round in 1..3) {
        $roles = if ($round -eq 2) { 'data','os' } else { 'os','data' }
        foreach ($kind in $orders[$round-1].Split(' ')) {
            foreach ($role in $roles) {
                $path = $paths[$role]
                if ((Get-Item -LiteralPath $path).Length -ne 1GB) { throw 'Unexpected test file size' }
                $xml = Join-Path $archive.FullName "$round-$role-$kind.xml"
                $flags = @('-t1','-d10','-W2','-Sh','-L','-Rxml') + $profiles[$kind] + $path
                $job = Start-Process -FilePath $tool -ArgumentList $flags -Wait -PassThru -WindowStyle Hidden -RedirectStandardOutput $xml -RedirectStandardError "$xml.err"
                if ($job.ExitCode -ne 0) { throw "DiskSpd failed, check $xml.err" }

                $doc = [xml](Get-Content -LiteralPath $xml -Raw)
                $version = $doc.Results.System.Tool.Version
                $cpu = $doc.Results.System.ProcessorName.Trim()
                $span = $doc.Results.TimeSpan
                $target = $span.Thread.Target
                $seconds = [double]$span.TestTimeSeconds
                $ops = [long]$target.IOCount
                $bytes = [long]$target.BytesCount
                $p99 = [double]$span.SelectSingleNode('Latency/Bucket[number(Percentile)=99]/TotalMilliseconds').InnerText
                $usage = [double]$span.CpuUtilization.Average.UsagePercent
                $block = if ($kind[0] -eq 'r') { 4KB } else { 1MB }
                $count = if ($kind[1] -eq 'r') { $target.ReadCount } else { $target.WriteCount }
                if ($version -notmatch '^2\.3(\.|$)' -or !$cpu -or $span.ThreadCount -ne 1 -or
                    $seconds -lt 9.9 -or $seconds -gt 11 -or $ops -le 0 -or $ops -ne [long]$count -or
                    $bytes -ne $ops * $block -or $p99 -le 0 -or $usage -lt 0 -or $usage -gt 100) {
                    throw "Unexpected DiskSpd result in $xml"
                }
                $rows.Add(@($round, $role, $kind, [math]::Round($ops / $seconds, 2),
                    [math]::Round($bytes / 1MB / $seconds, 2), [math]::Round($p99, 3), [math]::Round($usage, 2)))
            }
        }
    }
    $ended = [DateTime]::UtcNow.ToString('o')
    $after = Get-VerifiedEncryption
    if ($state.os -ne $after.os -or $state.data -ne $after.data) { throw 'Encryption method changed' }
    if ($rows.Count -ne 24) { throw 'Incomplete benchmark' }
    $json = [ordered]@{
        vm = $vm; os = $state.os; data = $state.data; cpu = $cpu; version = $version
        started = $started; ended = $ended; rows = $rows.ToArray()
    } | ConvertTo-Json -Compress -Depth 5
    if ([Text.Encoding]::UTF8.GetByteCount($json) -ge 3900) { throw 'Run Command summary too large' }
    [IO.File]::WriteAllText((Join-Path $archive.FullName 'summary.json'), $json)
} finally {
    $rng.Dispose()
    foreach ($file in $paths.Values) { Remove-Item -LiteralPath $file }
}
$json
