param([string]$Path = $PSScriptRoot)
$root = (Resolve-Path -LiteralPath $Path).Path
$out = Join-Path $root "structure.txt"
$lines = [System.Collections.Generic.List[string]]::new()

function Format-Size([long]$b) {
    if ($b -ge 1MB) { return ("{0:N1} MB" -f ($b/1MB)) }
    if ($b -ge 1KB) { return ("{0:N1} KB" -f ($b/1KB)) }
    return "$b B"
}

function Add-Tree([string]$dir, [string]$prefix) {
    Get-ChildItem -LiteralPath $dir -Force -ErrorAction SilentlyContinue |
        Sort-Object @{Expression={$_.PSIsContainer};Descending=$true}, Name |
        ForEach-Object {
            if ($_.PSIsContainer) {
                $lines.Add($prefix + "+-- " + $_.Name + "\")
                Add-Tree $_.FullName ($prefix + "|   ")
            } else {
                $lines.Add($prefix + "+-- " + $_.Name + "  [" + (Format-Size $_.Length) + "]")
            }
        }
}

$lines.Add("Folder: $root")
$lines.Add("Generated: $(Get-Date -Format 'yyyy-MM-dd HH:mm')")
$lines.Add("")
$lines.Add("=== TREE ===")
Add-Tree $root ""
$lines.Add("")
$lines.Add("=== TOP-LEVEL FOLDER SIZES ===")
Get-ChildItem -LiteralPath $root -Directory -Force | ForEach-Object {
    $sum = (Get-ChildItem -LiteralPath $_.FullName -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
    $lines.Add(("{0,10:N1} MB  {1}\" -f ($sum/1MB), $_.Name))
}
$lines.Add("")
$lines.Add("=== 20 LARGEST FILES ===")
Get-ChildItem -LiteralPath $root -Recurse -File -Force -ErrorAction SilentlyContinue |
    Sort-Object Length -Descending | Select-Object -First 20 |
    ForEach-Object { $lines.Add(("{0,10:N1} MB  {1}" -f ($_.Length/1MB), $_.FullName.Substring($root.Length+1))) }

$lines | Set-Content -LiteralPath $out -Encoding UTF8
Write-Host "Saved: $out"
