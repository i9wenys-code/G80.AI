using System;
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using Microsoft.Web.WebView2.Core;

namespace EraDesktop;

public partial class MainWindow : Window
{
    private const string ApiHealthUrl = "http://127.0.0.1:8000/api/v1/health";
    private const int WatchdogIntervalSeconds = 12;
    private const int FailuresBeforeRestart = 2;
    private const int RestartBudget = 5;
    private static readonly TimeSpan RestartBudgetWindow = TimeSpan.FromMinutes(10);

    // 本机回环地址必须绕开系统代理，否则健康检查会被代理吞掉。
    private static readonly HttpClient Health = new(new HttpClientHandler { UseProxy = false })
    {
        Timeout = TimeSpan.FromSeconds(1.5)
    };

    private Process? _backend;
    private Process? _worker;
    private Timer? _watchdog;
    private int _missCount;
    private int _restartCount;
    private DateTime _restartWindowStart = DateTime.UtcNow;
    private int _tickBusy;
    private volatile bool _closing;

    private readonly string _configPath = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "80era", "desktop.json");
    private readonly string _webViewDataPath = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "80era", "webview2");

    public MainWindow()
    {
        InitializeComponent();
        Loaded += async (_, _) => await StartWorkbenchAsync();
        Closed += (_, _) => ShutdownBackend();
    }

    private async Task StartWorkbenchAsync()
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(_configPath)!);
            var config = LoadConfig();
            await StartBackendIfConfiguredAsync(config);

            Directory.CreateDirectory(_webViewDataPath);
            MigrateLegacyWebViewData();
            var webViewEnvironment = await CoreWebView2Environment.CreateAsync(
                null, _webViewDataPath, null);
            await WorkbenchView.EnsureCoreWebView2Async(webViewEnvironment);
            var settings = WorkbenchView.CoreWebView2.Settings;
            settings.AreDefaultContextMenusEnabled = false;
            settings.AreDevToolsEnabled = config.DeveloperMode;
            settings.IsStatusBarEnabled = false;
            settings.IsZoomControlEnabled = true;

            var webRoot = Path.Combine(AppContext.BaseDirectory, "wwwroot");
            var index = Path.Combine(webRoot, "index.html");
            if (File.Exists(index))
            {
                WorkbenchView.CoreWebView2.SetVirtualHostNameToFolderMapping(
                    "80era.local", webRoot, CoreWebView2HostResourceAccessKind.DenyCors);
                // A stable URL can keep a previous release's HTML in WebView2's HTTP cache.
                // 只给入口加版本号是不够的：assets/*.js 是普通静态文件，换 bundle 后旧 chunk
                // 仍可能从缓存里出来，出现「界面文案没变、按钮像坏了」这种假故障。
                // 每次启动都清一次缓存，代价只是首屏重新读一遍本地文件。
                try
                {
                    WorkbenchView.CoreWebView2.Profile.ClearBrowsingDataAsync(
                        CoreWebView2BrowsingDataKinds.DiskCache).GetAwaiter().GetResult();
                }
                catch { /* 清不掉就照常加载，别为了缓存把启动搞挂。 */ }
                var webVersion = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(index)))[..16];
                WorkbenchView.Source = new Uri($"https://80era.local/index.html?v={webVersion}");
            }
            else if (config.AllowDevelopmentServer)
            {
                WorkbenchView.Source = new Uri("http://127.0.0.1:5173");
            }
            else
            {
                MessageBox.Show("未找到桌面工作台资源。请重新安装，或在开发配置中启用 Vite 服务。",
                    "80era 启动失败", MessageBoxButton.OK, MessageBoxImage.Error);
                Close();
                return;
            }

            StartWatchdog();
        }
        catch (Exception ex)
        {
            MessageBox.Show($"80era 初始化失败：{ex.Message}", "启动错误",
                MessageBoxButton.OK, MessageBoxImage.Error);
            Close();
        }
    }

    private void MigrateLegacyWebViewData()
    {
        var target = Path.Combine(_webViewDataPath, "EBWebView");
        if (Directory.Exists(target) && Directory.GetFileSystemEntries(target).Length > 0)
            return;

        foreach (var name in new[] { "80era短剧工作台.exe.WebView2", "80era.exe.WebView2" })
        {
            var source = Path.Combine(AppContext.BaseDirectory, name, "EBWebView");
            if (!Directory.Exists(source)) continue;
            try
            {
                CopyDirectory(source, target);
                return;
            }
            catch { /* A fresh profile is safe when an old profile is unreadable. */ }
        }
    }

    private static void CopyDirectory(string source, string target)
    {
        Directory.CreateDirectory(target);
        foreach (var directory in Directory.GetDirectories(source, "*", SearchOption.AllDirectories))
        {
            Directory.CreateDirectory(Path.Combine(target, Path.GetRelativePath(source, directory)));
        }
        foreach (var file in Directory.GetFiles(source, "*", SearchOption.AllDirectories))
        {
            var destination = Path.Combine(target, Path.GetRelativePath(source, file));
            Directory.CreateDirectory(Path.GetDirectoryName(destination)!);
            File.Copy(file, destination, true);
        }
    }

    private DesktopConfig LoadConfig()
    {
        try
        {
            if (File.Exists(_configPath))
                return JsonSerializer.Deserialize<DesktopConfig>(File.ReadAllText(_configPath))
                    ?? new DesktopConfig();
        }
        catch { /* Invalid config falls back to safe defaults. */ }
        return new DesktopConfig();
    }

    private async Task StartBackendIfConfiguredAsync(DesktopConfig config)
    {
        if (!config.AutoStartBackend) return;

        if (await IsApiHealthyAsync())
        {
            // 已有可用实例（上一次启动残留或调试用进程）：直接复用，不重复拉起。
            StartWorkerIfPackaged();
            return;
        }

        StartBackendProcess();
        if (_backend is null) return;

        var deadline = DateTime.UtcNow.AddSeconds(25);
        while (DateTime.UtcNow < deadline)
        {
            if (_backend.HasExited)
                throw new InvalidOperationException("本地 API 服务启动后立即退出，请检查 %LOCALAPPDATA%\\80era\\logs。");
            if (await IsApiHealthyAsync())
            {
                StartWorkerIfPackaged();
                return;
            }
            await Task.Delay(500);
        }
        throw new TimeoutException("等待本地 API 服务就绪超时（25 秒）。请检查端口 8000 是否被占用。");
    }

    private void StartBackendProcess()
    {
        var backendPath = Path.Combine(AppContext.BaseDirectory, "runtime", "backend", "80era-api.exe");
        if (!File.Exists(backendPath))
        {
            MessageBox.Show("未找到内置本地 API 服务。当前安装包可能是纯前端开发包，请重新运行完整发行构建。",
                "本地服务未安装", MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }

        _backend = new Process
        {
            StartInfo = new ProcessStartInfo
            {
                FileName = backendPath,
                WorkingDirectory = Path.GetDirectoryName(backendPath)!,
                UseShellExecute = false,
                CreateNoWindow = true
            },
            EnableRaisingEvents = true
        };
        _backend.Start();
    }

    private void StartWorkerIfPackaged()
    {
        if (_worker is { HasExited: false }) return;
        var workerPath = Path.Combine(AppContext.BaseDirectory, "runtime", "backend", "worker", "80era-worker.exe");
        if (!File.Exists(workerPath)) return;
        _worker = new Process
        {
            StartInfo = new ProcessStartInfo
            {
                FileName = workerPath,
                WorkingDirectory = Path.GetDirectoryName(workerPath)!,
                UseShellExecute = false,
                CreateNoWindow = true
            },
            EnableRaisingEvents = true
        };
        _worker.Start();
    }

    /// <summary>
    /// 本地 API 的生命周期独立于窗口：它一旦异常退出（崩溃、被另一个实例关窗带走、
    /// 端口释放），界面就会进入“点什么都没反应”的状态——因为界面本身是磁盘文件，
    /// 不需要 API 也能正常显示。守护线程每 12 秒探活一次，连续两次失败才重启，
    /// 且 10 分钟内最多重启 5 次，避免崩溃循环。
    /// </summary>
    private void StartWatchdog()
    {
        _watchdog ??= new Timer(_ => _ = WatchdogTickAsync(), null,
            TimeSpan.FromSeconds(WatchdogIntervalSeconds), TimeSpan.FromSeconds(WatchdogIntervalSeconds));
    }

    private async Task WatchdogTickAsync()
    {
        if (_closing) return;
        if (Interlocked.CompareExchange(ref _tickBusy, 1, 0) != 0) return;
        try
        {
            if (await IsApiHealthyAsync())
            {
                _missCount = 0;
                return;
            }

            if (++_missCount < FailuresBeforeRestart) return;
            _missCount = 0;
            RestartBackend();
        }
        catch { /* 守护线程本身不允许抛出 */ }
        finally { Interlocked.Exchange(ref _tickBusy, 0); }
    }

    private void RestartBackend()
    {
        if (_closing) return;

        var now = DateTime.UtcNow;
        if (now - _restartWindowStart > RestartBudgetWindow)
        {
            _restartWindowStart = now;
            _restartCount = 0;
        }
        if (_restartCount >= RestartBudget) return;

        var backendPath = Path.Combine(AppContext.BaseDirectory, "runtime", "backend", "80era-api.exe");
        if (!File.Exists(backendPath)) return;

        _restartCount++;
        StopProcess(_backend);
        _backend = null;
        try
        {
            StartBackendProcess();
            StartWorkerIfPackaged();
        }
        catch { /* 下一轮探活会再次尝试，超出预算后放弃 */ }
    }

    private static async Task<bool> IsApiHealthyAsync()
    {
        try
        {
            using var response = await Health.GetAsync(ApiHealthUrl);
            return response.IsSuccessStatusCode;
        }
        catch { return false; }
    }

    private void ShutdownBackend()
    {
        _closing = true;
        _watchdog?.Dispose();
        _watchdog = null;
        StopProcess(_worker);
        StopProcess(_backend);
    }

    private static void StopProcess(Process? process)
    {
        try
        {
            if (process is { HasExited: false })
            {
                process.CloseMainWindow();
                if (!process.WaitForExit(2500)) process.Kill(entireProcessTree: true);
            }
        }
        catch { /* Shutdown must remain safe if process already exited. */ }
        process?.Dispose();
    }

    private sealed class DesktopConfig
    {
        public bool DeveloperMode { get; set; } = false;
        public bool AllowDevelopmentServer { get; set; } = false;
        public bool AutoStartBackend { get; set; } = true;
    }
}
