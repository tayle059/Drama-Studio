using System.Diagnostics;
using System.Net.Http;
using System.Text.Json;

namespace DramaStudioLauncher;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        ApplicationConfiguration.Initialize();
        Application.Run(new LauncherForm());
    }
}

internal sealed class LauncherSettings
{
    public string Wan2GpRoot { get; set; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "Codex", "LTX-Drama");
    public int Port { get; set; } = 7862;
    public string ComfyUiRoot { get; set; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Documents", "Codex", "ComfyUI");
    public string ComfyUiPython { get; set; } = "";
    public string DataRoot { get; set; } = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Drama Studio", "Data");
}

internal sealed class LauncherForm : Form
{
    private readonly string _packageRoot = AppContext.BaseDirectory;
    private readonly string _settingsPath;
    private readonly string _defaultsPath;
    private readonly HttpClient _http = new() { Timeout = TimeSpan.FromSeconds(2) };
    private readonly TextBox _runtimePath = new();
    private readonly TextBox _comfyPath = new();
    private readonly TextBox _comfyPython = new();
    private readonly NumericUpDown _port = new();
    private readonly Button _browseRuntime = new();
    private readonly Button _browseComfy = new();
    private readonly Button _browseComfyPython = new();
    private readonly Label _status = new();
    private readonly Label _detail = new();
    private readonly Button _start = new();
    private readonly Button _open = new();
    private readonly Button _logs = new();
    private readonly Button _modelCheck = new();
    private readonly Button _stop = new();
    private readonly System.Windows.Forms.Timer _healthTimer = new();
    private Process? _server;
    private Process? _comfy;
    private LauncherSettings _settings;
    private bool _closing;

    public LauncherForm()
    {
        _settingsPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Drama Studio", "settings.json");
        _defaultsPath = Path.Combine(_packageRoot, "DramaStudio.settings.json");
        _settings = LoadSettings();
        Text = "Drama Studio";
        MinimumSize = new Size(650, 450);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(18, 24, 38);
        ForeColor = Color.White;
        Font = new Font("Segoe UI", 10F);

        BuildLayout();
        ApplySettings();
        _healthTimer.Interval = 1500;
        _healthTimer.Tick += async (_, _) => await CheckHealthAsync();
        _healthTimer.Start();
        Shown += async (_, _) =>
        {
            if (IsServerReachable())
            {
                SetStatus("Studio is already running", "The local cinema workspace is ready.", Color.LightGreen);
                OpenBrowser();
            }
            else
            {
                await StartServerAsync();
            }
        };
        FormClosing += (_, _) =>
        {
            _closing = true;
            StopServer();
            StopComfyUi();
        };
    }

    private void BuildLayout()
    {
        var root = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            Padding = new Padding(32),
            ColumnCount = 1,
            RowCount = 6,
            BackColor = BackColor
        };
        root.RowStyles.Add(new RowStyle(SizeType.Absolute, 60));
        root.RowStyles.Add(new RowStyle(SizeType.Absolute, 42));
        root.RowStyles.Add(new RowStyle(SizeType.Absolute, 28));
        root.RowStyles.Add(new RowStyle(SizeType.Absolute, 72));
        root.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        root.RowStyles.Add(new RowStyle(SizeType.Absolute, 48));

        var title = new Label
        {
            Text = "DRAMA STUDIO",
            Dock = DockStyle.Fill,
            Font = new Font("Segoe UI", 23F, FontStyle.Bold),
            ForeColor = Color.FromArgb(255, 188, 82),
            TextAlign = ContentAlignment.MiddleLeft
        };
        root.Controls.Add(title, 0, 0);

        var subtitle = new Label
        {
            Text = "Local cinema workspace · LTX-2.5 video + native voice",
            Dock = DockStyle.Fill,
            ForeColor = Color.FromArgb(190, 198, 214),
            TextAlign = ContentAlignment.MiddleLeft
        };
        root.Controls.Add(subtitle, 0, 1);

        _status.Text = "Preparing local studio…";
        _status.Dock = DockStyle.Fill;
        _status.Font = new Font("Segoe UI", 12F, FontStyle.Bold);
        _status.ForeColor = Color.FromArgb(255, 188, 82);
        root.Controls.Add(_status, 0, 2);

        _detail.Text = "The launcher will start the local renderer and open the studio in your browser.";
        _detail.Dock = DockStyle.Fill;
        _detail.ForeColor = Color.FromArgb(190, 198, 214);
        root.Controls.Add(_detail, 0, 3);

        var settings = new TableLayoutPanel { Dock = DockStyle.Top, AutoSize = true, ColumnCount = 2, RowCount = 5 };
        settings.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 150));
        settings.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        settings.Controls.Add(FieldLabel("LTX runtime"), 0, 0);
        _runtimePath.Dock = DockStyle.Fill;
        _runtimePath.BackColor = Color.FromArgb(35, 46, 67);
        _runtimePath.ForeColor = Color.White;
        var runtimeRow = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, Margin = new Padding(0) };
        runtimeRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        runtimeRow.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 105));
        runtimeRow.Controls.Add(_runtimePath, 0, 0);
        _browseRuntime.Text = "Browse…";
        _browseRuntime.Dock = DockStyle.Fill;
        _browseRuntime.FlatStyle = FlatStyle.Flat;
        _browseRuntime.BackColor = Color.FromArgb(55, 68, 94);
        _browseRuntime.ForeColor = Color.White;
        _browseRuntime.Click += (_, _) => BrowseRuntime();
        runtimeRow.Controls.Add(_browseRuntime, 1, 0);
        settings.Controls.Add(runtimeRow, 1, 0);
        settings.Controls.Add(FieldLabel("Local port"), 0, 1);
        _port.Minimum = 1024;
        _port.Maximum = 65535;
        _port.Width = 100;
        _port.BackColor = Color.FromArgb(35, 46, 67);
        _port.ForeColor = Color.White;
        settings.Controls.Add(_port, 1, 1);
        settings.Controls.Add(FieldLabel("ComfyUI folder"), 0, 2);
        _comfyPath.Dock = DockStyle.Fill;
        _comfyPath.BackColor = Color.FromArgb(35, 46, 67);
        _comfyPath.ForeColor = Color.White;
        var comfyRow = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, Margin = new Padding(0) };
        comfyRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        comfyRow.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 105));
        comfyRow.Controls.Add(_comfyPath, 0, 0);
        _browseComfy.Text = "Browse…";
        _browseComfy.Dock = DockStyle.Fill;
        _browseComfy.FlatStyle = FlatStyle.Flat;
        _browseComfy.BackColor = Color.FromArgb(55, 68, 94);
        _browseComfy.ForeColor = Color.White;
        _browseComfy.Click += (_, _) => BrowseComfyUi();
        comfyRow.Controls.Add(_browseComfy, 1, 0);
        settings.Controls.Add(comfyRow, 1, 2);
        settings.Controls.Add(FieldLabel("ComfyUI Python"), 0, 3);
        _comfyPython.Dock = DockStyle.Fill;
        _comfyPython.BackColor = Color.FromArgb(35, 46, 67);
        _comfyPython.ForeColor = Color.White;
        var comfyPythonRow = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, Margin = new Padding(0) };
        comfyPythonRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        comfyPythonRow.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 105));
        comfyPythonRow.Controls.Add(_comfyPython, 0, 0);
        _browseComfyPython.Text = "Browse…";
        _browseComfyPython.Dock = DockStyle.Fill;
        _browseComfyPython.FlatStyle = FlatStyle.Flat;
        _browseComfyPython.BackColor = Color.FromArgb(55, 68, 94);
        _browseComfyPython.ForeColor = Color.White;
        _browseComfyPython.Click += (_, _) => BrowseComfyPython();
        comfyPythonRow.Controls.Add(_browseComfyPython, 1, 0);
        settings.Controls.Add(comfyPythonRow, 1, 3);
        var hint = new Label
        {
            Text = "The model, CUDA, and FFmpeg remain in the selected runtime folders; episodes stay in this app folder. Leave ComfyUI Python empty to auto-detect a local venv or uv Python.",
            AutoSize = true,
            ForeColor = Color.FromArgb(150, 160, 180),
            Padding = new Padding(0, 8, 0, 0)
        };
        settings.Controls.Add(hint, 1, 4);
        root.Controls.Add(settings, 0, 4);

        var buttons = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.LeftToRight, WrapContents = false };
        _start.Text = "Start / restart studio";
        _open.Text = "Open studio";
        _logs.Text = "Open logs";
        _modelCheck.Text = "Check models";
        _stop.Text = "Stop";
        foreach (var button in new[] { _start, _open, _logs, _modelCheck, _stop })
        {
            button.AutoSize = true;
            button.Height = 36;
            button.FlatStyle = FlatStyle.Flat;
            button.BackColor = Color.FromArgb(55, 68, 94);
            button.ForeColor = Color.White;
            button.Padding = new Padding(12, 0, 12, 0);
            buttons.Controls.Add(button);
        }
        _start.Click += async (_, _) => await StartServerAsync(true);
        _open.Click += (_, _) => OpenBrowser();
        _logs.Click += (_, _) => OpenLogs();
        _modelCheck.Click += async (_, _) => await RunModelCheckAsync();
        _stop.Click += (_, _) => StopServer();
        root.Controls.Add(buttons, 0, 5);
        Controls.Add(root);
    }

    private static Label FieldLabel(string text) => new()
    {
        Text = text,
        Dock = DockStyle.Fill,
        ForeColor = Color.FromArgb(210, 216, 228),
        TextAlign = ContentAlignment.MiddleLeft
    };

    private LauncherSettings LoadSettings()
    {
        try
        {
            if (File.Exists(_settingsPath))
                return JsonSerializer.Deserialize<LauncherSettings>(File.ReadAllText(_settingsPath)) ?? new LauncherSettings();
            if (File.Exists(_defaultsPath))
                return JsonSerializer.Deserialize<LauncherSettings>(File.ReadAllText(_defaultsPath)) ?? new LauncherSettings();
        }
        catch { }
        return new LauncherSettings();
    }

    private void ApplySettings()
    {
        _runtimePath.Text = _settings.Wan2GpRoot;
        _comfyPath.Text = _settings.ComfyUiRoot;
        _comfyPython.Text = ResolveComfyPython(_settings.ComfyUiPython);
        _port.Value = Math.Clamp(_settings.Port, 1024, 65535);
        if (string.IsNullOrWhiteSpace(_settings.ComfyUiRoot))
            _settings.ComfyUiRoot = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Documents", "Codex", "ComfyUI");
    }

    private void SaveSettings()
    {
        _settings.Wan2GpRoot = _runtimePath.Text.Trim();
        _settings.ComfyUiRoot = _comfyPath.Text.Trim();
        _settings.ComfyUiPython = _comfyPython.Text.Trim();
        _settings.Port = (int)_port.Value;
        Directory.CreateDirectory(Path.GetDirectoryName(_settingsPath)!);
        File.WriteAllText(_settingsPath, JsonSerializer.Serialize(_settings, new JsonSerializerOptions { WriteIndented = true }));
    }

    private void PrepareDataRoot()
    {
        var dataRoot = DataRoot;
        Directory.CreateDirectory(dataRoot);
        CopySeedDirectory("episodes");
        CopySeedDirectory("outputs");
        Directory.CreateDirectory(Path.Combine(dataRoot, "work"));
        Directory.CreateDirectory(Path.Combine(dataRoot, ".cache"));
    }

    private void CopySeedDirectory(string name)
    {
        var source = Path.Combine(_packageRoot, name);
        var target = Path.Combine(DataRoot, name);
        if (Directory.Exists(target) || !Directory.Exists(source)) return;
        CopyDirectory(source, target);
        if (string.Equals(name, "episodes", StringComparison.OrdinalIgnoreCase))
            RewriteSeedEpisodePaths(target);
    }

    private void RewriteSeedEpisodePaths(string episodesRoot)
    {
        // Packaged seed episodes may contain absolute references to the
        // extracted ZIP folder. Once copied into the update-safe data folder,
        // rewrite only that package prefix so references remain valid after
        // first launch and future app upgrades.
        var packagePrefix = _packageRoot.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        var dataPrefix = DataRoot.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        if (string.IsNullOrWhiteSpace(packagePrefix) || string.IsNullOrWhiteSpace(dataPrefix)) return;
        foreach (var jsonPath in Directory.EnumerateFiles(episodesRoot, "*.json", SearchOption.AllDirectories))
        {
            try
            {
                var text = File.ReadAllText(jsonPath);
                var rewritten = text.Replace(packagePrefix, dataPrefix, StringComparison.OrdinalIgnoreCase);
                if (!string.Equals(text, rewritten, StringComparison.Ordinal))
                    File.WriteAllText(jsonPath, rewritten);
            }
            catch
            {
                // A single optional revision should not prevent the local
                // studio from opening; the episode remains available for
                // manual repair in the diagnostics workspace.
            }
        }
    }

    private static void CopyDirectory(string source, string target)
    {
        Directory.CreateDirectory(target);
        foreach (var file in Directory.EnumerateFiles(source))
            File.Copy(file, Path.Combine(target, Path.GetFileName(file)), overwrite: false);
        foreach (var directory in Directory.EnumerateDirectories(source))
            CopyDirectory(directory, Path.Combine(target, Path.GetFileName(directory)));
    }

    private string StudioUrl => $"http://127.0.0.1:{_port.Value}/?__theme=dark";
    private string PythonPath => Path.Combine(_runtimePath.Text.Trim(), ".venv", "Scripts", "python.exe");
    private string ScriptPath => Path.Combine(_packageRoot, "cinema.py");
    private string DataRoot => Path.GetFullPath(string.IsNullOrWhiteSpace(_settings.DataRoot)
        ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Drama Studio", "Data")
        : _settings.DataRoot.Trim());
    private string LogPath => Path.Combine(DataRoot, "work", "launcher-server.log");
    private string ComfyPythonPath => ResolveComfyPython(_comfyPython.Text.Trim());
    private string ComfyScriptPath => Path.Combine(_settings.ComfyUiRoot.Trim(), "main.py");
    private string ComfyConfigPath => Path.Combine(_settings.ComfyUiRoot.Trim(), "extra_model_paths.yaml");
    private string ComfyLogPath => Path.Combine(DataRoot, "work", "launcher-comfyui.log");
    private string ModelReportScriptPath => Path.Combine(_packageRoot, "model_setup_report.py");
    private string ModelReportPath => Path.Combine(DataRoot, "outputs", "model-setup-report.md");

    private void BrowseRuntime()
    {
        using var dialog = new FolderBrowserDialog
        {
            Description = "Choose the LTX-Drama folder containing .venv\\Scripts\\python.exe.",
            SelectedPath = Directory.Exists(_runtimePath.Text.Trim()) ? _runtimePath.Text.Trim() : Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments)
        };
        if (dialog.ShowDialog(this) == DialogResult.OK)
            _runtimePath.Text = dialog.SelectedPath;
    }

    private void BrowseComfyUi()
    {
        using var dialog = new FolderBrowserDialog
        {
            Description = "Choose the ComfyUI folder containing main.py.",
            SelectedPath = Directory.Exists(_comfyPath.Text.Trim()) ? _comfyPath.Text.Trim() : Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments)
        };
        if (dialog.ShowDialog(this) == DialogResult.OK)
            _comfyPath.Text = dialog.SelectedPath;
    }

    private void BrowseComfyPython()
    {
        using var dialog = new OpenFileDialog
        {
            Title = "Choose the Python executable used by ComfyUI",
            Filter = "Python executable|python.exe|All files|*.*",
            FileName = File.Exists(_comfyPython.Text.Trim()) ? _comfyPython.Text.Trim() : "python.exe",
            CheckFileExists = true,
        };
        if (dialog.ShowDialog(this) == DialogResult.OK)
            _comfyPython.Text = dialog.FileName;
    }

    private string ResolveComfyPython(string configured)
    {
        var candidates = new List<string>
        {
            configured,
            Path.Combine(_settings.ComfyUiRoot.Trim(), ".venv", "Scripts", "python.exe"),
            Path.Combine(_settings.ComfyUiRoot.Trim(), "venv", "Scripts", "python.exe"),
            PythonPath,
        };
        foreach (var uvRoot in new[]
        {
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "uv", "python"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "uv", "python"),
        })
        {
            try
            {
                if (Directory.Exists(uvRoot))
                {
                    candidates.AddRange(Directory.EnumerateFiles(uvRoot, "python.exe", SearchOption.AllDirectories)
                        .OrderByDescending(path => path, StringComparer.OrdinalIgnoreCase));
                }
            }
            catch { }
        }
        return candidates.FirstOrDefault(File.Exists) ?? configured;
    }

    private async Task StartServerAsync(bool restart = false)
    {
        if (restart) StopServer();
        SaveSettings();
        if (!File.Exists(ScriptPath))
        {
            SetStatus("App files are incomplete", $"Could not find {ScriptPath}", Color.Salmon);
            return;
        }
        if (!File.Exists(PythonPath))
        {
            SetStatus("LTX runtime not found", $"Choose the folder containing .venv\\Scripts\\python.exe. Current path: {PythonPath}", Color.Salmon);
            return;
        }
        try
        {
            PrepareDataRoot();
        }
        catch (Exception ex)
        {
            SetStatus("Data folder unavailable", $"Could not prepare {DataRoot}: {ex.Message}", Color.Salmon);
            return;
        }
        StartComfyUi();
        var logPath = LogPath;
        var info = new ProcessStartInfo(PythonPath, "cinema.py")
        {
            WorkingDirectory = _packageRoot,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true
        };
        info.Environment["WAN2GP_ROOT"] = _runtimePath.Text.Trim();
        info.Environment["COMFYUI_ROOT"] = _settings.ComfyUiRoot.Trim();
        info.Environment["DRAMA_STUDIO_DATA_ROOT"] = DataRoot;
        info.Environment["DRAMA_STUDIO_PORT"] = _port.Value.ToString();
        info.Environment["DRAMA_STUDIO_COMFYUI_ENDPOINT"] = "http://127.0.0.1:8188";
        info.Environment["PYTHONUTF8"] = "1";
        info.Environment["GRADIO_ANALYTICS_ENABLED"] = "False";
        try
        {
            _server = new Process { StartInfo = info, EnableRaisingEvents = true };
            _server.OutputDataReceived += (_, e) => AppendLog(logPath, e.Data);
            _server.ErrorDataReceived += (_, e) => AppendLog(logPath, e.Data);
            _server.Exited += (_, _) =>
            {
                if (!_closing) BeginInvoke(() => SetStatus("Studio stopped", "The local server exited. Start it again to continue.", Color.Salmon));
            };
            _server.Start();
            _server.BeginOutputReadLine();
            _server.BeginErrorReadLine();
            SetStatus("Starting local studio…", "Loading Gradio and checking the renderer. The first start can take a moment.", Color.FromArgb(255, 188, 82));
            await WaitForStudioAsync();
        }
        catch (Exception ex)
        {
            SetStatus("Could not start studio", ex.Message, Color.Salmon);
        }
    }

    private async Task WaitForStudioAsync()
    {
        for (var i = 0; i < 45; i++)
        {
            if (IsServerReachable())
            {
                SetStatus("Studio ready", "Your local cinema workspace is ready in the browser.", Color.LightGreen);
                OpenBrowser();
                return;
            }
            await Task.Delay(1000);
        }
        SetStatus("Studio is still starting", "Open the browser when ready, or inspect work\\launcher-server.log for startup details.", Color.FromArgb(255, 188, 82));
    }

    private void StartComfyUi()
    {
        if (IsComfyReachable()) return;
        if (!File.Exists(ComfyScriptPath) || !File.Exists(ComfyPythonPath))
        {
            AppendLog(ComfyLogPath, $"ComfyUI was not started. Check {_settings.ComfyUiRoot} and choose a Python executable that has the ComfyUI dependencies.");
            return;
        }
        try
        {
            var info = new ProcessStartInfo(ComfyPythonPath,
                $"\"{ComfyScriptPath}\" --listen 127.0.0.1 --port 8188 --extra-model-paths-config \"{ComfyConfigPath}\" --disable-auto-launch")
            {
                WorkingDirectory = _settings.ComfyUiRoot.Trim(),
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
            info.Environment["WAN2GP_ROOT"] = _runtimePath.Text.Trim();
            info.Environment["COMFYUI_ROOT"] = _settings.ComfyUiRoot.Trim();
            info.Environment["PYTHONUTF8"] = "1";
            _comfy = new Process { StartInfo = info, EnableRaisingEvents = true };
            _comfy.OutputDataReceived += (_, e) => AppendLog(ComfyLogPath, e.Data);
            _comfy.ErrorDataReceived += (_, e) => AppendLog(ComfyLogPath, e.Data);
            _comfy.Start();
            _comfy.BeginOutputReadLine();
            _comfy.BeginErrorReadLine();
            AppendLog(ComfyLogPath, "Started local ComfyUI on http://127.0.0.1:8188.");
        }
        catch (Exception ex)
        {
            AppendLog(ComfyLogPath, $"Could not start ComfyUI: {ex.Message}");
        }
    }

    private bool IsComfyReachable()
    {
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, "http://127.0.0.1:8188/system_stats");
            using var response = _http.Send(request);
            return (int)response.StatusCode < 500;
        }
        catch { return false; }
    }

    private void StopComfyUi()
    {
        if (_comfy is null) return;
        try
        {
            if (!_comfy.HasExited) _comfy.Kill(entireProcessTree: true);
            _comfy.Dispose();
        }
        catch { }
        finally { _comfy = null; }
    }

    private bool IsServerReachable()
    {
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, StudioUrl);
            using var response = _http.Send(request);
            return (int)response.StatusCode < 500;
        }
        catch { return false; }
    }

    private async Task CheckHealthAsync()
    {
        if (_closing || _server is null || _server.HasExited) return;
        if (IsServerReachable() && _status.Text.StartsWith("Starting", StringComparison.Ordinal))
            SetStatus("Studio ready", "Your local cinema workspace is ready in the browser.", Color.LightGreen);
        await Task.CompletedTask;
    }

    private void OpenBrowser()
    {
        try { Process.Start(new ProcessStartInfo(StudioUrl) { UseShellExecute = true }); }
        catch (Exception ex) { SetStatus("Could not open browser", ex.Message, Color.Salmon); }
    }

    private void OpenLogs()
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(LogPath)!);
            if (!File.Exists(LogPath)) File.WriteAllText(LogPath, "Drama Studio has not written a server log yet.\r\n");
            Process.Start(new ProcessStartInfo(LogPath) { UseShellExecute = true });
        }
        catch (Exception ex) { SetStatus("Could not open logs", ex.Message, Color.Salmon); }
    }

    private async Task RunModelCheckAsync()
    {
        SaveSettings();
        PrepareDataRoot();
        if (!File.Exists(PythonPath))
        {
            SetStatus("LTX runtime not found", $"Choose the folder containing .venv\\Scripts\\python.exe. Current path: {PythonPath}", Color.Salmon);
            return;
        }
        if (!File.Exists(ModelReportScriptPath))
        {
            SetStatus("Model checker is missing", $"Could not find {ModelReportScriptPath}", Color.Salmon);
            return;
        }
        Directory.CreateDirectory(Path.Combine(_packageRoot, "outputs"));
        var info = new ProcessStartInfo(PythonPath, $"\"{ModelReportScriptPath}\"")
        {
            WorkingDirectory = _packageRoot,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        info.Environment["WAN2GP_ROOT"] = _runtimePath.Text.Trim();
        info.Environment["COMFYUI_ROOT"] = _settings.ComfyUiRoot.Trim();
        info.Environment["DRAMA_STUDIO_DATA_ROOT"] = DataRoot;
        info.Environment["PYTHONUTF8"] = "1";
        info.Environment["GRADIO_ANALYTICS_ENABLED"] = "False";
        try
        {
            using var process = new Process { StartInfo = info };
            process.Start();
            var stdout = await process.StandardOutput.ReadToEndAsync();
            var stderr = await process.StandardError.ReadToEndAsync();
            await process.WaitForExitAsync();
            if (process.ExitCode != 0)
            {
                var detail = string.IsNullOrWhiteSpace(stderr) ? stdout.Trim() : stderr.Trim();
                SetStatus("Model check failed", string.IsNullOrWhiteSpace(detail) ? "Inspect the launcher logs." : detail, Color.Salmon);
                return;
            }
            SetStatus("Model check complete", "The readiness report was refreshed for the selected local runtimes.", Color.LightGreen);
            if (File.Exists(ModelReportPath))
                Process.Start(new ProcessStartInfo(ModelReportPath) { UseShellExecute = true });
        }
        catch (Exception ex)
        {
            SetStatus("Could not run model check", ex.Message, Color.Salmon);
        }
    }

    private void StopServer()
    {
        if (_server is null) return;
        try
        {
            if (!_server.HasExited) _server.Kill(entireProcessTree: true);
            _server.Dispose();
        }
        catch { }
        finally { _server = null; }
        if (!_closing) SetStatus("Studio stopped", "The renderer is no longer using the GPU.", Color.FromArgb(190, 198, 214));
    }

    private void SetStatus(string title, string detail, Color color)
    {
        if (InvokeRequired) { BeginInvoke(() => SetStatus(title, detail, color)); return; }
        _status.Text = title;
        _status.ForeColor = color;
        _detail.Text = detail;
    }

    private static void AppendLog(string path, string? line)
    {
        if (line is null) return;
        try { File.AppendAllText(path, $"[{DateTime.Now:O}] {line}{Environment.NewLine}"); } catch { }
    }
}
