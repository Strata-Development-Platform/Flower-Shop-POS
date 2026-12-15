using System.Drawing.Printing;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Win32;

internal static class Program
{
    [STAThread]
    private static void Main(string[] args)
    {
        using var mutex = new Mutex(true, "Local\\FlowerShopPrintConnector", out var isFirst);
        if (!isFirst)
        {
            if (!args.Contains("--background"))
                MessageBox.Show("The print connector is already running. Open its printer icon near the Windows clock.",
                    "Flower Shop POS Print Connector");
            return;
        }
        ApplicationConfiguration.Initialize();
        Application.Run(new ConnectorForm(args.Contains("--background")));
    }
}

internal sealed class ConnectorForm : Form
{
    private static readonly string StateDirectory = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "StrataFlowerShopPOS", "PrintConnector");
    private static readonly string StateFile = Path.Combine(StateDirectory, "connection.bin");
    private const string RegistryPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string RegistryName = "FlowerShopPrintConnector";
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    private readonly WebView2 preview = new() { Size = new Size(1450, 900), Location = new Point(0, 360), TabStop = false };
    private readonly TextBox address = new() { Dock = DockStyle.Top, PlaceholderText = "https://your-pos-address" };
    private readonly TextBox code = new() { Dock = DockStyle.Top, PlaceholderText = "Paste the pairing code", UseSystemPasswordChar = true };
    private readonly TextBox remoteAppId = new() { Dock = DockStyle.Top, PlaceholderText = "Clover remote application ID" };
    private readonly Button identify = new() { Text = "Identify USB Mini", AutoSize = true };
    private readonly Label identity = new() { Dock = DockStyle.Top, Height = 44 };
    private readonly Button pair = new() { Text = "Pair computer", AutoSize = true };
    private readonly Button forget = new() { Text = "Forget connection", AutoSize = true };
    private readonly Label status = new() { Dock = DockStyle.Top, Height = 62, Padding = new Padding(0, 12, 0, 0) };
    private readonly CheckBox autoStart = new() { Text = "Start when I sign in to Windows", AutoSize = true };
    private readonly NotifyIcon tray;
    private readonly System.Windows.Forms.Timer timer = new() { Interval = 3000 };
    private readonly HttpClient http = new(new HttpClientHandler
    {
        AllowAutoRedirect = false,
        UseCookies = false,
        UseDefaultCredentials = false,
        MaxResponseHeadersLength = 16,
    })
    {
        Timeout = TimeSpan.FromSeconds(12),
        MaxResponseContentBufferSize = 14 * 1024 * 1024,
    };
    private readonly bool background;
    private Connection? connection;
    private bool busy;
    private bool exit;
    private (string Id, string State)? pending;
    private string? documentUrl;
    private string? documentHtml;
    private bool hasTicketFont;
    private readonly string rendererDirectory = Path.Combine(StateDirectory, "render-" + Guid.NewGuid().ToString("N"));
    private static readonly string TicketScript = LoadTicketScript();

    internal ConnectorForm(bool background)
    {
        this.background = background;
        Text = "Flower Shop POS Print Connector";
        ClientSize = new Size(530, 425);
        MinimumSize = MaximumSize = Size;
        StartPosition = FormStartPosition.CenterScreen;
        var body = new Panel { Dock = DockStyle.Fill, Padding = new Padding(16) };
        var buttons = new FlowLayoutPanel { Dock = DockStyle.Top, Height = 42, Padding = new Padding(0, 8, 0, 0) };
        buttons.Controls.AddRange([pair, forget]);
        var usbButtons = new FlowLayoutPanel { Dock = DockStyle.Top, Height = 34 };
        usbButtons.Controls.Add(identify);
        body.Controls.Add(identity);
        body.Controls.Add(usbButtons);
        body.Controls.Add(remoteAppId);
        body.Controls.Add(new Label { Text = "Clover Mini USB setup", Dock = DockStyle.Top, Height = 24 });
        body.Controls.Add(autoStart);
        identify.Click += async (_, _) => await IdentifyMini();
        body.Controls.Add(status);
        body.Controls.Add(buttons);
        body.Controls.Add(code);
        body.Controls.Add(new Label { Text = "Pairing code from POS Settings → Printing", Dock = DockStyle.Top, Height = 24 });
        body.Controls.Add(address);
        body.Controls.Add(new Label { Text = "POS address", Dock = DockStyle.Top, Height = 24 });
        autoStart.Dock = DockStyle.Top;
        Controls.Add(preview);
        Controls.Add(body);
        var menu = new ContextMenuStrip();
        menu.Items.Add("Open Print Connector", null, (_, _) => OpenWindow());
        menu.Items.Add("Exit", null, (_, _) =>
        {
            if (busy) { status.Text = "Wait for the current connector request to finish."; OpenWindow(); return; }
            exit = true;
            Close();
        });
        tray = new NotifyIcon { Text = Text, Icon = SystemIcons.Application, Visible = true, ContextMenuStrip = menu };
        tray.DoubleClick += (_, _) => OpenWindow();
        pair.Click += async (_, _) => await Pair();
        forget.Click += (_, _) => Forget();
        try
        {
            using var registry = Registry.CurrentUser.OpenSubKey(RegistryPath);
            autoStart.Checked = registry?.GetValue(RegistryName) != null;
            if (File.Exists(StateFile))
            {
                var clear = ProtectedData.Unprotect(File.ReadAllBytes(StateFile), null, DataProtectionScope.CurrentUser);
                var saved = JsonSerializer.Deserialize<Connection>(clear, Json);
                if (saved is not null) connection = new Connection(NormalizeAddress(saved.Address), saved.Token);
            }
        }
        catch (Exception) { status.Text = "Could not load the saved connection. Pair the connector again."; }
        autoStart.CheckedChanged += (_, _) => ConfigureStartup();
        address.Text = connection?.Address ?? "";
        if (status.Text.Length == 0) status.Text = connection is null ? "Enter the POS address and pairing code." : "Connecting…";
        forget.Enabled = connection is not null;
        Shown += (_, _) => { if (background && connection is not null) Hide(); timer.Start(); };
        timer.Tick += async (_, _) => await Poll();
        FormClosing += (_, e) =>
        {
            if (!exit && e.CloseReason == CloseReason.UserClosing) { e.Cancel = true; Hide(); }
        };
        FormClosed += (_, _) =>
        {
            CloverUsbClient.StopIdle();
            timer.Dispose();
            tray.Dispose();
            http.Dispose();
            preview.Dispose();
            try { Directory.Delete(rendererDirectory, true); } catch (IOException) { } catch (UnauthorizedAccessException) { }
        };
    }

    private void OpenWindow() { Show(); WindowState = FormWindowState.Normal; Activate(); }

    private void ConfigureStartup()
    {
        try
        {
            using var registry = Registry.CurrentUser.CreateSubKey(RegistryPath);
            if (autoStart.Checked) registry.SetValue(RegistryName, $"\"{Application.ExecutablePath}\" --background");
            else registry.DeleteValue(RegistryName, false);
        }
        catch (Exception) { status.Text = "Windows did not let the connector change startup settings."; }
    }

    private static string NormalizeAddress(string value)
    {
        if (!Uri.TryCreate(value.Trim(), UriKind.Absolute, out var uri) || uri.Scheme != Uri.UriSchemeHttps ||
            uri.UserInfo.Length != 0 || uri.AbsolutePath != "/" || uri.Query.Length != 0 || uri.Fragment.Length != 0)
            throw new ArgumentException("Enter the HTTPS POS address, without a page path.");
        return uri.GetLeftPart(UriPartial.Authority);
    }

    private async Task<T> Request<T>(string server, string endpoint, object data, string? token = null)
    {
        using var request = new HttpRequestMessage(HttpMethod.Post, server + "/api/terminal-print/device/" + endpoint)
        {
            Content = JsonContent.Create(data)
        };
        if (token != null) request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        using var response = await http.SendAsync(request);
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadFromJsonAsync<T>(Json) ?? throw new IOException("The POS returned an empty reply.");
    }

    private async Task Pair()
    {
        if (busy) return;
        string server;
        try { server = NormalizeAddress(address.Text); }
        catch (ArgumentException error) { status.Text = error.Message; return; }
        var input = code.Text.Trim();
        if (input.Length != 32 || input.Any(c => !Uri.IsHexDigit(c)))
        {
            status.Text = "Paste the pairing code from POS Settings → Printing.";
            return;
        }
        busy = true; pair.Enabled = forget.Enabled = false;
        try
        {
            var result = await Request<PairReply>(server, "pair", new { code = input.ToLowerInvariant() });
            Directory.CreateDirectory(StateDirectory);
            var paired = new Connection(server, result.Token);
            var temporaryFile = StateFile + ".new";
            var clear = JsonSerializer.SerializeToUtf8Bytes(paired, Json);
            File.WriteAllBytes(temporaryFile, ProtectedData.Protect(clear, null, DataProtectionScope.CurrentUser));
            File.Move(temporaryFile, StateFile, true);
            CloverUsbClient.StopIdle();
            connection = paired;
            pending = null;
            code.Clear();
            autoStart.Checked = true;
            status.Text = "Paired. The printer list will appear in the POS.";
        }
        catch (HttpRequestException error) when (error.StatusCode == HttpStatusCode.Unauthorized)
        {
            status.Text = "The code expired or was already used. Generate a new code in the POS.";
        }
        catch (Exception) { status.Text = "Could not pair. Check the HTTPS address and try a new code."; }
        finally { busy = false; pair.Enabled = true; forget.Enabled = connection is not null; }
    }

    private void Forget()
    {
        if (busy || MessageBox.Show("Remove the POS connection from this computer?", Text,
            MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
        try
        {
            CloverUsbClient.StopIdle();
            File.Delete(StateFile);
            connection = null;
            pending = null;
            autoStart.Checked = false;
            forget.Enabled = false;
            status.Text = "Disconnected. You can pair this computer again.";
        }
        catch (Exception) { status.Text = "Windows could not remove the saved POS connection."; }
    }

    private async Task IdentifyMini()
    {
        if (busy) { identity.Text = "The connector is busy. Try again after the current request."; return; }
        var appId = remoteAppId.Text.Trim();
        if (appId.Length == 0) { identity.Text = "Enter your Clover remote application ID above."; return; }
        if (!CloverUsbClient.Installed) { identity.Text = "Install the latest Windows connector to enable Clover USB."; return; }
        busy = true;
        identify.Enabled = pair.Enabled = forget.Enabled = false;
        identity.Text = "Waiting for USB Pay Display on the Mini…";
        try
        {
            CloverUsbClient.StopIdle();
            identity.Text = await CloverUsbClient.Identify(appId)
                ?? "Mini did not respond. Check USB Pay Display, the data cable, Clover driver, and remote application ID.";
        }
        catch (Exception) { identity.Text = "Could not start the Clover USB worker. Check the installation and .NET Framework 4.8.1."; }
        finally { busy = false; identify.Enabled = pair.Enabled = true; forget.Enabled = connection is not null; }
    }

    private async Task Poll()
    {
        if (busy || connection is null) return;
        busy = true; pair.Enabled = forget.Enabled = false;
        try
        {
            if (pending is { } previous)
            {
                await Request<JsonElement>(connection.Address, "result", new { id = previous.Id, state = previous.State }, connection.Token);
                pending = null;
            }
            var outbox = CloverUsbClient.Outbox(StateDirectory,connection.Token);
            if (File.Exists(outbox))
            {
                await Request<JsonElement>(connection.Address, "result", CloverUsbClient.Load(outbox), connection.Token);
                File.Delete(outbox);
            }
            string[] printers = await Task.Run(() => PrinterSettings.InstalledPrinters.Cast<string>().ToArray());
            bool checkBrand = CloverUsbClient.CheckBrand;
            var reply = await Request<PollReply>(connection.Address, "poll",
                new { printers, clover_usb = CloverUsbClient.Installed, clover_idle = checkBrand }, connection.Token);
            status.Text = $"Connected · {printers.Length} Windows printer(s)";
            if (reply.Clover is { } command)
            {
                status.Text = command.Action == "sale" ? "Waiting for payment on the Clover Mini…" : "Checking the previous Clover payment…";
                CloverUsbClient.StopIdle();
                var payment = await CloverUsbClient.Execute(command);
                CloverUsbClient.Save(outbox,payment);
                await Request<JsonElement>(connection.Address,"result",payment,connection.Token);
                File.Delete(outbox);
                status.Text = "Clover payment status returned to the POS.";
            }
            else if (reply.PaymentPending)
            {
                CloverUsbClient.StopIdle();
            }
            else if (checkBrand && reply.Job is null)
            {
                await CloverUsbClient.SetBrand(reply.Idle);
            }
            if (reply.Job is { } job)
            {
                var result = printers.Contains(job.Printer, StringComparer.Ordinal) ? await Print(job) : "failed";
                pending = (job.Id, result);
                await Request<JsonElement>(connection.Address, "result", new { id = job.Id, state = result }, connection.Token);
                pending = null;
                status.Text = result == "sent" ? "Last job sent to the Windows print queue."
                    : result == "failed" ? "The last job was not submitted. Check the selected printer or document."
                    : "Windows could not confirm the last job. Check the printer before trying again.";
            }
        }
        catch (HttpRequestException error) when (error.StatusCode == HttpStatusCode.Unauthorized ||
                                                  error.StatusCode == HttpStatusCode.NotFound)
        {
            CloverUsbClient.StopIdle();
            status.Text = "Connection revoked or unavailable. Pair again in POS Settings.";
        }
        catch (Exception) { status.Text = "Could not reach the POS. Retrying automatically."; }
        finally { busy = false; pair.Enabled = true; forget.Enabled = connection is not null; }
    }

    private async Task InitializeRenderer()
    {
        if (preview.CoreWebView2 is not null) return;
        var environment = await CoreWebView2Environment.CreateAsync(userDataFolder: rendererDirectory);
        await preview.EnsureCoreWebView2Async(environment);
        var core = preview.CoreWebView2 ?? throw new InvalidOperationException("The print renderer did not start.");
        core.Settings.AreDefaultScriptDialogsEnabled = false;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.IsWebMessageEnabled = false;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.IsPasswordAutosaveEnabled = false;
        core.Settings.IsGeneralAutofillEnabled = false;
        core.Profile.IsGeneralAutofillEnabled = false;
        core.NavigationStarting += (_, e) =>
        {
            if (e.Uri != documentUrl && e.Uri != "about:blank") e.Cancel = true;
        };
        core.NewWindowRequested += (_, e) => e.Handled = true;
        core.PermissionRequested += (_, e) => e.State = CoreWebView2PermissionState.Deny;
        core.DownloadStarting += (_, e) => e.Cancel = true;
        core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
            CoreWebView2WebResourceRequestSourceKinds.All);
        core.WebResourceRequested += (_, e) =>
        {
            if (e.Request.Uri.StartsWith("data:", StringComparison.OrdinalIgnoreCase)) return;
            if (e.Request.Uri == documentUrl && e.ResourceContext == CoreWebView2WebResourceContext.Document && documentHtml is { } html)
            {
                var stream = new MemoryStream(Encoding.UTF8.GetBytes(html), writable: false);
                e.Response = environment.CreateWebResourceResponse(stream, 200, "OK",
                    "Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n" +
                    "Content-Security-Policy: default-src 'none'; img-src data:; style-src 'unsafe-inline'; " +
                    (hasTicketFont ? "font-src data:; " : "") + "base-uri 'none'; form-action 'none'; sandbox allow-scripts");
            }
            else e.Response = environment.CreateWebResourceResponse(null, 403, "Forbidden", "");
        };
    }

    private async Task<string> Print(PrintJob job)
    {
        if (job.Copies < 1 || job.Copies > 5) return "failed";
        if (job.Raw != null)
        {
            try { return await Task.Run(() => RawPrinter.Send(job.Printer, Convert.FromBase64String(job.Raw), job.Copies)); }
            catch (Exception) { return "uncertain"; }
        }
        if (job.Html is null || job.Paper is not ("letter" or "legal" or "driver")) return "failed";
        bool submitting = false;
        try
        {
            await InitializeRenderer();
            var core = preview.CoreWebView2 ?? throw new InvalidOperationException("The print renderer did not start.");
            documentUrl = "https://pos-print.invalid/" + Guid.NewGuid().ToString("N");
            documentHtml = job.Html;
            hasTicketFont = job.FitTicket && job.Html.Contains("data:font/woff2;base64,", StringComparison.Ordinal);
            var loaded = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            void OnLoad(object? sender, CoreWebView2NavigationCompletedEventArgs args) => loaded.TrySetResult(args.IsSuccess);
            core.NavigationCompleted += OnLoad;
            try
            {
                core.Navigate(documentUrl);
                if (!await loaded.Task.WaitAsync(TimeSpan.FromSeconds(20))) return "failed";
            }
            finally { core.NavigationCompleted -= OnLoad; }
            if (job.FitTicket)
            {
                // Navigation can finish before the typeface is ready for card measurements.
                if (hasTicketFont)
                {
                    await core.ExecuteScriptAsync("document.fonts.forEach(face => face.load());");
                    for (int attempt = 0; ; attempt++)
                    {
                        var ready = await core.ExecuteScriptAsync(
                            "document.fonts.size > 0 && [...document.fonts].every(face => face.status === 'loaded')");
                        if (ready == "true") break;
                        if (attempt >= 40) return "failed";
                        await Task.Delay(50);
                    }
                }
                var fitted = await core.ExecuteScriptAsync("(() => {" + TicketScript +
                    "\nfitTicket(); return !document.body.classList.contains('ticket-overflow'); })()");
                if (fitted != "true") return "failed";
            }
            var print = core.Environment.CreatePrintSettings();
            print.PrinterName = job.Printer;
            print.Copies = job.Copies;
            print.ScaleFactor = 1.0;
            print.ShouldPrintBackgrounds = true;
            print.ShouldPrintHeaderAndFooter = false;
            if (job.Paper != "driver")
            {
                print.MediaSize = CoreWebView2PrintMediaSize.Custom;
                print.PageWidth = 8.5;
                print.PageHeight = job.Paper == "legal" ? 14 : 11;
            }
            print.Orientation = job.Paper == "legal" ? CoreWebView2PrintOrientation.Landscape : CoreWebView2PrintOrientation.Portrait;
            if (job.Paper == "legal")
                print.MarginTop = print.MarginBottom = print.MarginLeft = print.MarginRight = 0;
            submitting = true;
            return await core.PrintAsync(print) switch
            {
                CoreWebView2PrintStatus.Succeeded => "sent",
                CoreWebView2PrintStatus.PrinterUnavailable => "failed",
                _ => "uncertain",
            };
        }
        catch (Exception) { return submitting ? "uncertain" : "failed"; }
        finally
        {
            documentUrl = null;
            documentHtml = null;
            hasTicketFont = false;
            preview.CoreWebView2?.Navigate("about:blank");
        }
    }

    private static string LoadTicketScript()
    {
        using var stream = typeof(ConnectorForm).Assembly.GetManifestResourceStream("OrderTicket.js")!;
        using var reader = new StreamReader(stream);
        return reader.ReadToEnd();
    }

    private sealed record Connection(string Address, string Token);
    private sealed record PairReply(string Token);
    private sealed record PollReply(PrintJob? Job, CloverCommand? Clover, CloverBrand? Idle,
        [property: JsonPropertyName("payment_pending")] bool PaymentPending);
    private sealed record PrintJob(string Id, string Printer, int Copies, string? Paper, string? Html, string? Raw,
        [property: JsonPropertyName("fit_ticket")] bool FitTicket);
}

internal static class RawPrinter
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct DocInfo { public string Document; public string? Output; public string DataType; }

    [DllImport("winspool.drv", EntryPoint = "OpenPrinterW", ExactSpelling = true, CharSet = CharSet.Unicode)]
    private static extern bool OpenPrinter(string name, out IntPtr printer, IntPtr defaults);
    [DllImport("winspool.drv", ExactSpelling = true, CharSet = CharSet.Unicode)]
    private static extern uint StartDocPrinterW(IntPtr printer, uint level, ref DocInfo document);
    [DllImport("winspool.drv")] private static extern bool StartPagePrinter(IntPtr printer);
    [DllImport("winspool.drv")] private static extern bool WritePrinter(IntPtr printer, byte[] data, uint size, out uint written);
    [DllImport("winspool.drv")] private static extern bool EndPagePrinter(IntPtr printer);
    [DllImport("winspool.drv")] private static extern bool EndDocPrinter(IntPtr printer);
    [DllImport("winspool.drv")] private static extern bool AbortPrinter(IntPtr printer);
    [DllImport("winspool.drv")] private static extern bool ClosePrinter(IntPtr printer);

    internal static string Send(string name, byte[] data, int copies)
    {
        if (data.Length == 0 || !OpenPrinter(name, out var printer, IntPtr.Zero)) return "failed";
        try
        {
            for (int index = 0; index < copies; index++)
            {
                var doc = new DocInfo { Document = "Flower Shop POS receipt", DataType = "RAW" };
                if (StartDocPrinterW(printer, 1, ref doc) == 0) return index == 0 ? "failed" : "uncertain";
                if (!StartPagePrinter(printer) || !WritePrinter(printer, data, (uint)data.Length, out var written) ||
                    written != data.Length || !EndPagePrinter(printer) || !EndDocPrinter(printer))
                {
                    AbortPrinter(printer);
                    return "uncertain";
                }
            }
            return "sent";
        }
        finally { ClosePrinter(printer); }
    }
}
