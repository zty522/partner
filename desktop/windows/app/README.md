# Partner desktop shell (Windows)

The product window on Windows is `PartnerApp.exe`: a small WinForms host that
renders the local Partner page in WebView2 (no browser chrome, native window
controls, no page reload shortcuts, no text selection on UI chrome).  The core
still runs as the local web + executor processes; `scripts/install.ps1` installs
this shell next to the checkout (`<install>\app\`) and creates a **Partner**
shortcut on the Desktop and in the Start Menu that starts the core and opens
the window.

Files:

| file | purpose |
| --- | --- |
| `PartnerApp.cs` | window source (borderless 1296×828, titlebar drag/min/max/close via `window.chrome.webview`, `__PARTNER_APP__` flag, `AreBrowserAcceleratorKeysEnabled=false`) |
| `PartnerApp.exe` | prebuilt binary compiled from `PartnerApp.cs` |
| `build.ps1` | rebuilds `PartnerApp.exe` with the built-in .NET Framework `csc.exe` |
| `partner.ico` | window and shortcut icon |
| `Microsoft.Web.WebView2.*.dll`, `WebView2Loader.dll` | WebView2 SDK (runtime is the system Edge WebView2 on Windows 11) |

Rebuild:

```powershell
powershell -ExecutionPolicy Bypass -File desktop\windows\app\build.ps1
```

Shortcut target (created by the installer):

```
<install>\.venv\Scripts\pythonw.exe -m partner.desktop.launcher ^
    --app-exe "<install>\app\PartnerApp.exe" --exit-with-app --app-protocol args
```

Closing the window stops the core processes the launcher started
(`--exit-with-app`); `partner --status` / `partner --stop` also work.  On
Linux/macOS the same page is used from the browser (`partner` prints the URL).
