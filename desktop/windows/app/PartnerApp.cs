// PartnerApp — native Windows window shell for the Partner web console.
// Borderless 1296x828 window hosting the page in WebView2 (Chromium), so the
// page's own 44px titlebar is the only titlebar (DSH-like form): no browser
// chrome.  The page tells the host what to do through
// window.chrome.webview.postMessage(JSON.stringify({type:"partner-window", action:"..."}))
// and the host injects window.__PARTNER_APP__ = true before any page script runs.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PartnerWin
{
    public class PartnerApp : Form
    {
        [DllImport("user32.dll")] static extern bool ReleaseCapture();
        [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);
        [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
        [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

        const int WM_NCLBUTTONDOWN = 0xA1;
        const int HTCAPTION = 2;

        static readonly Regex ActionRe = new Regex("\"action\"\\s*:\\s*\"([a-zA-Z]+)\"", RegexOptions.Compiled);

        readonly string startUrl;
        readonly int winW, winH;
        readonly string debugPort;
        WebView2 webView;

        [STAThread]
        public static void Main(string[] args)
        {
            try { SetProcessDPIAware(); } catch { }
            string url = "http://127.0.0.1:8765/improve";
            int w = 1296, h = 828;
            string debugPort = null;
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "--url" && i + 1 < args.Length) url = args[++i];
                else if (a == "--width" && i + 1 < args.Length) { int.TryParse(args[++i], out w); }
                else if (a == "--height" && i + 1 < args.Length) { int.TryParse(args[++i], out h); }
                else if (a == "--debug-port" && i + 1 < args.Length) debugPort = args[++i];
            }
            if (w < 640) w = 1296;
            if (h < 480) h = 828;
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new PartnerApp(url, w, h, debugPort));
        }

        public PartnerApp(string url, int w, int h, string debugPort)
        {
            startUrl = url; winW = w; winH = h; this.debugPort = debugPort;
            Text = "Partner";
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            BackColor = Color.FromArgb(245, 246, 248);
            ShowInTaskbar = true;
            AutoScaleMode = AutoScaleMode.None;
            try { Icon = new Icon(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "partner.ico")); } catch { }
            Rectangle area = Screen.PrimaryScreen.WorkingArea;
            int x = area.Left + Math.Max(0, (area.Width - winW) / 2);
            int y = area.Top + Math.Max(0, (area.Height - winH) / 2);
            Bounds = new Rectangle(x, y, winW, winH);
            KeyPreview = true;
            KeyDown += delegate(object s, KeyEventArgs ev)
            {
                // Native-app feel: F5 must not reload the page.
                if (ev.KeyCode == Keys.F5) { ev.Handled = true; }
            };
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            try
            {
                int pref = 2; // DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND (Win11)
                DwmSetWindowAttribute(Handle, 33, ref pref, 4);
            }
            catch { }
        }

        protected override async void OnLoad(EventArgs e)
        {
            base.OnLoad(e);
            try
            {
                string dataDir = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "webview2-data");
                Directory.CreateDirectory(dataDir);
                CoreWebView2EnvironmentOptions opts = null;
                if (!string.IsNullOrEmpty(debugPort))
                    opts = new CoreWebView2EnvironmentOptions("--remote-debugging-port=" + debugPort);
                CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, dataDir, opts);
                webView = new WebView2();
                webView.Dock = DockStyle.Fill;
                try { webView.DefaultBackgroundColor = Color.White; } catch { }
                Controls.Add(webView);
                await webView.EnsureCoreWebView2Async(env);
                CoreWebView2 core = webView.CoreWebView2;
                core.Settings.AreDefaultContextMenusEnabled = false;
                core.Settings.AreDevToolsEnabled = !string.IsNullOrEmpty(debugPort);
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsZoomControlEnabled = false;
                // Native-app feel: no browser shortcuts (F5 / Ctrl+R reload, Ctrl+P, zoom...).
                core.Settings.AreBrowserAcceleratorKeysEnabled = false;
                core.AddScriptToExecuteOnDocumentCreatedAsync("window.__PARTNER_APP__ = true;");
                core.WebMessageReceived += OnWebMessage;
                core.DocumentTitleChanged += OnDocumentTitleChanged;
                core.NewWindowRequested += OnNewWindowRequested;
                core.Navigate(startUrl);
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "Partner 窗口启动失败：" + ex.Message + "\n\n可继续使用 Edge 回退模式（start.ps1 会自动处理）。",
                    "Partner", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
            }
        }

        void OnDocumentTitleChanged(object sender, object e)
        {
            try
            {
                string t = webView.CoreWebView2.DocumentTitle;
                if (!string.IsNullOrEmpty(t)) Text = t;
            }
            catch { }
        }

        void OnNewWindowRequested(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            try
            {
                string uri = e.Uri;
                if (uri.StartsWith("http://127.0.0.1:8765") || uri.StartsWith("http://localhost:8765"))
                {
                    webView.CoreWebView2.Navigate(uri);
                }
                else
                {
                    Process.Start(uri);
                }
            }
            catch { }
        }

        void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            string json = null;
            try { json = e.TryGetWebMessageAsString(); } catch { return; }
            if (string.IsNullOrEmpty(json)) return;
            Match m = ActionRe.Match(json);
            if (!m.Success) return;
            string action = m.Groups[1].Value;
            if (action == "minimize")
            {
                WindowState = FormWindowState.Minimized;
            }
            else if (action == "maximize")
            {
                if (WindowState == FormWindowState.Maximized)
                {
                    WindowState = FormWindowState.Normal;
                }
                else
                {
                    try { MaximizedBounds = Screen.FromControl(this).WorkingArea; } catch { }
                    WindowState = FormWindowState.Maximized;
                }
            }
            else if (action == "close")
            {
                Close();
            }
            else if (action == "drag")
            {
                try
                {
                    ReleaseCapture();
                    SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero);
                }
                catch { }
            }
        }
    }
}
