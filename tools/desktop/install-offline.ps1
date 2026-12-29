# PowerShell 7. The builder pins the payload and both source commits.
param(
    [Parameter(Mandatory)][string]$Root,
    [ValidateSet('Install','Update','Repair','Rollback','Check','Start')][string]$Action='Install',
    [switch]$InterruptBeforeSwitch
)
$ErrorActionPreference='Stop'
$Root=[IO.Path]::GetFullPath($Root)
$state=Join-Path $Root 'active.json'
$versions=Join-Path $Root 'versions'
$archive=Join-Path $PSScriptRoot 'payload.zip'
$expected='@PAYLOAD_SHA256@'
function Test-DesktopVersion([string]$Id) {
    if ($Id -notmatch '^[a-f0-9]{32}$') { throw 'Invalid release id' }
    $dir=Join-Path $versions $Id
    $exe=Join-Path $dir 'Hiro.exe'
    $python=Join-Path $dir 'runtime/python.exe'
    $env:HIRO_HOME=Join-Path $Root 'data'
    if (!(Test-Path -LiteralPath "$dir/runtime/hiro-offline")) { throw 'Missing offline marker' }
    $revPath=Join-Path $dir 'revision.json'
    $dllPath=Join-Path $dir 'components/GakuAutoTools.dll'
    if (!(Test-Path -LiteralPath $revPath) -or !(Test-Path -LiteralPath $dllPath)) { throw 'Missing component manifest or DLL' }
    $rev=Get-Content -LiteralPath $revPath -Raw|ConvertFrom-Json
    if (!$rev.dll -or (Get-FileHash -LiteralPath $dllPath -Algorithm SHA256).Hash -ne $rev.dll) { throw 'Component DLL checksum mismatch' }
    $p=Start-Process -FilePath $exe -ArgumentList '--rc1-check' -Wait -PassThru -WindowStyle Hidden
    if ($p.ExitCode -ne 0) {throw "Desktop check failed ($($p.ExitCode))"}
    $res=& $python -I -m hiro.cli.main settings show
    if ($LASTEXITCODE -or !(($res|ConvertFrom-Json).ok)) { throw 'Runtime settings check failed' }
}
if (!(Test-Path -LiteralPath $state) -and (Test-Path -LiteralPath $Root) -and
    (Get-ChildItem -LiteralPath $Root -Force | Where-Object Name -NotIn 'versions','.offline-lock')) {
    throw 'Choose a new, empty installation directory'
}
[IO.Directory]::CreateDirectory($versions)|Out-Null
$lock=[IO.File]::Open((Join-Path $Root '.offline-lock'),'OpenOrCreate','ReadWrite','None')
try {
    $active=if(Test-Path -LiteralPath $state){Get-Content -LiteralPath $state -Raw|ConvertFrom-Json}
    if ($Action -in 'Check','Start') {
        Test-DesktopVersion $active.current
        if ($Action -eq 'Start') {& "$versions/$($active.current)/Hiro.exe"}
        return
    }
    if ($Action -ne 'Install' -and !$active) {throw 'No installed version'}
    if ($Action -eq 'Install' -and $active) {throw 'Already installed'}
    if ($Action -eq 'Rollback') {
        $id=$active.previous
    } else {
        if ((Get-FileHash -LiteralPath $archive).Hash -ne $expected) {throw 'Payload checksum mismatch'}
        $id=[guid]::NewGuid().ToString('N')
        [IO.Compression.ZipFile]::ExtractToDirectory($archive,(Join-Path $versions $id))
    }
    Test-DesktopVersion $id
    $next=@{current=$id;previous=$active.current}
    if ($Action -eq 'Repair') {$next.previous=$active.previous}
    $next|ConvertTo-Json|Set-Content -LiteralPath "$state.new"
    if ($InterruptBeforeSwitch) {throw 'Interrupted before activation'}
    $service=$null
    try {
        if(Test-Path "$Root/data"){
            $service=[IO.File]::Open("$Root/data/service.lock",'OpenOrCreate','ReadWrite','None')
        }
        foreach($file in Get-ChildItem "$Root/data/jobs/*/job.json" -ErrorAction SilentlyContinue) {
            $job=Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json
            if($job.state -in 'starting','running','paused','stopping','takeover'){throw 'Unfinished job'}
        }
        [IO.File]::Move("$state.new",$state,$true)
    } finally {if ($service) {$service.Dispose()}}
    Write-Output "$Action $id"
} finally {
    $lock.Dispose()
}
