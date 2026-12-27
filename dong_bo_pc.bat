@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/3] Dang quet BTV + Antlive tren PC...
python get_links.py --only-extra --no-prompt
if errorlevel 1 (
    echo [Loi] Quet that bai!
    pause
    exit /b 1
)

echo.
echo [2/3] Dang day pc_extra.json len VPS Altare...
scp -P 26741 pc_extra.json root@nl-ams05.altare.global:/root/link-bong-da/pc_extra.json
if errorlevel 1 (
    echo [Loi] Khong day duoc file len VPS!
    pause
    exit /b 1
)

echo.
echo [3/3] Dang gop M3U + logo 2 doi + push GitHub tren VPS...
ssh root@nl-ams05.altare.global -p 26741 "cd /root/link-bong-da && source .venv/bin/activate && python get_links.py --no-prompt --no-warp --skip-extra && git add -A -- thethao_tonghop.m3u logos config.json && (git diff --cached --quiet || (git commit -m 'Sync PC extra (BTV/Antlive) + VPS M3U' && (git push origin main || (git pull --no-rebase -X ours --no-edit origin main && git push origin main))))"

echo.
echo Hoan tat! Mo mpvMe / Televizo lam moi playlist la co du 6 nguon.
pause
