# Wafer Level Test System

## 在 Windows 從 GitHub 原始碼建立執行檔

1. 安裝 **64 位元 Python 3**，安裝時勾選 Python launcher (`py`)。在 PowerShell 執行 `py -3 --version` 確認可用。
2. 下載專案（`git clone <repository URL>`，或在 GitHub 下載 ZIP 並解壓縮）。在 PowerShell 切換到**專案根目錄**。
3. 執行：

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\packaging\build_waferlevel.ps1
   ```

腳本會建立 `venv`、安裝 `requirements.txt` 與 `requirements-build.txt`，再使用 `packaging/waferlevel.spec` 建立 `dist/WaferLevel.exe`。第一次執行需要網路下載 Python 套件。再次執行同一指令可重新打包。

EXE 使用導引畫面 TP80 圖案的白底圖示 `assets/tp80_white.ico`；透明底版本保留在 `assets/tp80.ico`。若修改了 TP80 的繪圖程式，可先執行 `venv\Scripts\python.exe packaging\generate_tp80_icon.py` 重新產生兩個圖示，再打包。

請把 `dist/WaferLevel.exe`、`dist/Settings_DSA.toml`，以及有使用 prober 時的 `dist/prober_tcp_settings.json` 放在同一個可寫入的資料夾。設定與量測資料會寫在執行檔旁邊。只開 ROIC 儀器視窗可從該資料夾執行：

```powershell
.\WaferLevel.exe -ROIC
```

PyInstaller 需要在目標作業系統上打包：Windows 執行檔應在 Windows 建立。使用實際儀器的電腦還需安裝對應的 NI-VISA、NI-DAQmx 或 libusb 驅動；這些系統驅動不由 Python 套件或執行檔提供。首次執行單檔執行檔可能較慢。

若打包失敗，先確認 `py -3 --version` 可執行、網路可連線至 Python 套件來源，並查看 PowerShell 中第一個錯誤。若依賴環境已損壞，可刪除本機 `venv` 後重新執行腳本；`venv`、`build`、`dist` 均不納入 Git。

其他獨立執行檔可使用 `packaging/build_lcr_meter.ps1` 或 `packaging/build_bmt5000.ps1`；這兩支腳本目前仍需先建立 `venv` 並安裝 `requirements.txt`。
