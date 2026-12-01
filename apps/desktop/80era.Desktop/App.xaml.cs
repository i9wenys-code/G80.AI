using System;
using System.Threading;
using System.Windows;

namespace EraDesktop;

/// <summary>
/// 单实例启动器。
/// 原因：本地 API 是全局资源（固定占用 8000 端口），多开窗口会出现
/// “A 窗口启动的 API 被 B 窗口共用，关掉 A 时把 API 一起带走，B 变成空壳界面”。
/// 第二个实例不再创建窗口，而是唤醒已存在的窗口后退出。
/// </summary>
public partial class App : Application
{
    private const string MutexName = @"Local\80era.Desktop.SingleInstance";
    private const string ActivateEventName = @"Local\80era.Desktop.Activate";

    private Mutex? _instanceMutex;
    private bool _ownsInstanceMutex;
    private EventWaitHandle? _activateEvent;

    protected override void OnStartup(StartupEventArgs e)
    {
        _instanceMutex = new Mutex(true, MutexName, out var isFirstInstance);
        _ownsInstanceMutex = isFirstInstance;
        if (!isFirstInstance)
        {
            SignalExistingInstance();
            Environment.Exit(0);
        }

        StartActivationListener();

        var window = new MainWindow();
        MainWindow = window;
        window.Show();

        base.OnStartup(e);
    }

    private static void SignalExistingInstance()
    {
        try
        {
            if (EventWaitHandle.TryOpenExisting(ActivateEventName, out var handle))
            {
                using (handle) handle.Set();
            }
        }
        catch { /* 唤醒失败不影响退出 */ }
    }

    private void StartActivationListener()
    {
        _activateEvent = new EventWaitHandle(false, EventResetMode.AutoReset, ActivateEventName);
        var listener = new Thread(() =>
        {
            try
            {
                while (_activateEvent.WaitOne())
                {
                    Dispatcher.Invoke(() =>
                    {
                        if (MainWindow is not { } window) return;
                        if (window.WindowState == WindowState.Minimized)
                            window.WindowState = WindowState.Normal;
                        window.Show();
                        window.Activate();
                        window.Topmost = true;
                        window.Topmost = false;
                    });
                }
            }
            catch { /* 进程退出时等待句柄被释放，忽略 */ }
        })
        { IsBackground = true, Name = "80era-activate-listener" };
        listener.Start();
    }

    protected override void OnExit(ExitEventArgs e)
    {
        _activateEvent?.Dispose();
        if (_ownsInstanceMutex)
        {
            try { _instanceMutex?.ReleaseMutex(); }
            catch (ApplicationException) { /* 非拥有线程退出时由句柄释放恢复 */ }
        }
        _instanceMutex?.Dispose();
        base.OnExit(e);
    }
}
