param([Parameter(Mandatory)][string]$Python, [Parameter(Mandatory)][string]$Dll, [Parameter(Mandatory)][string]$Out)
$ErrorActionPreference='Stop'
$repo=(Resolve-Path "$PSScriptRoot/../..").Path
Set-Location $repo
$Out=[IO.Path]::GetFullPath($Out)
$sha=git rev-parse HEAD
if (git status --porcelain --untracked-files=no) {throw 'Commit changes first'}
$manifest=Get-Content compat/fixtures/gaku_protocol_manifest.json -Raw|ConvertFrom-Json
if ((Get-FileHash $Dll).Hash -ne $manifest.dllSha256) {throw 'Wrong native DLL'}
$stage=Join-Path $Out "stage-$sha"
$dist=Join-Path $Out "installer-$sha"
New-Item -ItemType Directory $stage,$dist|Out-Null
git archive -o "$Out/source-$sha.zip" HEAD src tools scripts vendor assets packages/hiro_local_core/src compat LICENSE LICENSE.GPL-3.0 pyproject.toml
if ($LASTEXITCODE) {throw 'git archive'}
[IO.Compression.ZipFile]::ExtractToDirectory("$Out/source-$sha.zip",$stage)
Push-Location app
try {
    go build -trimpath -ldflags "-H=windowsgui -X main.offlineRevision=$sha" -o "$stage/Hiro.exe" .
    if ($LASTEXITCODE) {throw 'go build'}
} finally {Pop-Location}
$base=& $Python -I -c "import sys;print(sys.base_prefix)"
$site=& $Python -I -c "import sysconfig;print(sysconfig.get_path('purelib'))"
if (!(Test-Path "$base/python310.dll") -or !(Test-Path "$site/gakumas_exam_rs")) {throw 'Use the prepared Python 3.10 environment'}
function Copy-Tree([string]$From,[string]$To,[string[]]$Exclude) {
    robocopy $From $To /E /XJ /R:1 /W:1 /XD __pycache__ @Exclude /XF *.pyc __editable__* _virtualenv* /NFL /NDL /NJH /NJS | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copy failed $From" }
}
Copy-Tree $base "$stage/runtime" @('site-packages','Scripts','test')
$target="$stage/runtime/Lib/site-packages"
Copy-Tree $site $target @('nodejs_wheel','basedpyright','ruff','.git')
"../../../src`n../../../packages/hiro_local_core/src"|Set-Content "$target/hiro-offline.pth" -Encoding ascii
$sha|Set-Content "$stage/runtime/hiro-offline"
$master='vendor/gakumas-player/data/master'
$commit=(Get-Content "$master/current.json" -Raw|ConvertFrom-Json).commit
New-Item -ItemType Directory "$stage/$master/$commit" -Force|Out-Null
Copy-Item "$master/current.json" "$stage/$master/"
Copy-Item "$master/$commit/catalog.sqlite" "$stage/$master/$commit/"
New-Item -ItemType Directory "$stage/cache/master","$stage/components"|Out-Null
Copy-Item cache/master/game.db "$stage/cache/master/"
Copy-Item cache/rapidocr "$stage/cache/" -Recurse
Copy-Item $Dll "$stage/components/GakuAutoTools.dll"
@{hiro=$sha;gaku=$manifest.sourceSha;dll=$manifest.dllSha256;master=$commit;approved_live_combination=$false}|ConvertTo-Json|Set-Content "$stage/revision.json"
[IO.Compression.ZipFile]::CreateFromDirectory($stage,"$dist/payload.zip",[IO.Compression.CompressionLevel]::Fastest,$false)
$hash=(Get-FileHash "$dist/payload.zip").Hash
(Get-Content "$PSScriptRoot/install-offline.ps1" -Raw).Replace('@PAYLOAD_SHA256@',$hash)|Set-Content "$dist/Install.ps1"
[IO.Compression.ZipFile]::CreateFromDirectory($dist,"$Out/Hiro-RC1-$sha.zip",[IO.Compression.CompressionLevel]::NoCompression,$false)
Get-FileHash "$Out/Hiro-RC1-$sha.zip","$stage/Hiro.exe","$dist/payload.zip"

