param(
    [Parameter(Mandatory=$true)][string]$Version,
    [string]$Message = "Release"
)
Set-Location $PSScriptRoot

# 1. Commit changes if any
git add -A
git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
    git commit -m "$Message (v$Version)"
    git push origin main
}

# 2. Tag and push
git tag -a "v$Version" -m "$Message"
git push origin "v$Version"

# 3. Archive KOD-Web + build_assets + ?? docs
$archive = "smeta-web-v$Version.tar.gz"
if (Test-Path $archive) { Remove-Item $archive }
tar -czf $archive KOD-Web build_assets "??_?????????????_??_???-???????.md" "??_?????????????_??_???-???????.docx"

# 4. Create GitHub release
gh release create "v$Version" $archive --title "v$Version" --notes "$Message"

Remove-Item $archive
Write-Host "Done: https://github.com/rmki163-glitch/smeta-web/releases/tag/v$Version"
