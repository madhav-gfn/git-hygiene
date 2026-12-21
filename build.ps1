# Build a standalone Windows terminal executable. Install the build extra once with:
#   python -m pip install -e ".[build]"
python -m PyInstaller --clean --onefile --name hygiene --paths src --collect-all git_hygiene --collect-all textual --collect-all send2trash --console hygiene_entry.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Built dist\hygiene.exe"
