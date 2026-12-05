param(
    [switch]$Plan,
    [switch]$Yes,
    [switch]$NoExtras,
    [string]$Drive = "",
    [string]$Query = ""
)

$script = Join-Path $PSScriptRoot "auto_rip.py"
$argsList = @($script)
if ($Plan) { $argsList += "--plan" }
if ($Yes) { $argsList += "--yes" }
if ($NoExtras) { $argsList += "--no-extras" }
if ($Drive) { $argsList += @("--drive", $Drive) }
if ($Query) { $argsList += @("--query", $Query) }

python @argsList
