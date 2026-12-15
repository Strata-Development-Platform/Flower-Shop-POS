using System.Diagnostics;
using System.Globalization;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;

internal sealed record CloverCommand(string Action, string Id, long Amount, string Serial,
    string Merchant, string Raid, string Register);
internal sealed record CloverBrand(string Serial, string Merchant, string Raid, string Register, string Payload);
internal sealed record CloverResult(string Id, string State, string? Payment, long Amount)
{
    public string Type => "clover_usb";
}

internal static class CloverUsbClient
{
    private static readonly string Worker = Path.Combine(AppContext.BaseDirectory, "CloverUsb", "FlowerShopCloverUsb.exe");
    internal static bool Installed => File.Exists(Worker);

    private static Process? idle;
    private static CloverBrand? currentBrand;
    private static DateTime nextCheck;
    internal static bool CheckBrand => Installed && DateTime.UtcNow >= nextCheck;

    // Only the idle child owns this pipe. It can never run a payment command.
    internal static void StopIdle()
    {
        nextCheck = DateTime.MinValue;
        if (idle is null) return;
        try
        {
            if (!idle.HasExited)
            {
                idle.StandardInput.Close();
                if (!idle.WaitForExit(750)) { idle.Kill(); idle.WaitForExit(750); }
            }
        }
        catch (Exception ex) when (ex is InvalidOperationException or IOException or System.ComponentModel.Win32Exception) { }
        finally { idle.Dispose(); idle = null; currentBrand = null; }
    }

    internal static async Task SetBrand(CloverBrand? brand)
    {
        if (brand is not null && brand == currentBrand && idle is { HasExited: false })
        {
            nextCheck = DateTime.UtcNow.AddMinutes(1);
            return;
        }
        StopIdle();
        nextCheck = DateTime.UtcNow.AddMinutes(1);
        if (brand is null || string.IsNullOrEmpty(brand.Payload) || brand.Payload.Length > 36000) return;
        var start = new ProcessStartInfo(Worker) { CreateNoWindow = true, UseShellExecute = false,
            RedirectStandardInput = true, WorkingDirectory = Path.GetDirectoryName(Worker)! };
        foreach (var arg in new[] { "--idle", brand.Raid, brand.Merchant, brand.Serial, brand.Register })
            start.ArgumentList.Add(arg);
        try
        {
            idle = Process.Start(start);
            if (idle is null) return;
            await idle.StandardInput.WriteLineAsync(brand.Payload).WaitAsync(TimeSpan.FromSeconds(2));
            currentBrand = brand;
        }
        catch (Exception ex) when (ex is InvalidOperationException or IOException or TimeoutException or System.ComponentModel.Win32Exception)
        {
            StopIdle();
            nextCheck = DateTime.UtcNow.AddMinutes(1);
        }
    }

    internal static async Task<CloverResult> Execute(CloverCommand job)
    {
        var unknown = new CloverResult(job.Id, "pending", null, 0);
        if (job.Action is not ("sale" or "lookup") || !Regex.IsMatch(job.Id, "^[a-f0-9]{32}$")) return unknown;
        var output = await RunWorker(new[] {job.Action, job.Id, job.Amount.ToString(CultureInfo.InvariantCulture),
            job.Raid, job.Merchant, job.Serial, job.Register}, 135);
        if (output is null) return unknown;
        var reply = output.Split(' ');
        if (reply.Length == 1 && (reply[0] == "rejected" || reply[0] == "declined"))
            return new(job.Id, reply[0], null, 0);
        if (reply.Length == 3 && reply[0] == "approved" && Regex.IsMatch(reply[1],"^[A-Za-z0-9]{13}$") &&
            long.TryParse(reply[2],out long cents) && cents == job.Amount) return new(job.Id,"approved",reply[1],cents);
        return unknown;
    }

    internal static Task<string?> Identify(string remoteAppId) =>
        RunWorker(new[] {"--identify", remoteAppId}, 25);

    private static async Task<string?> RunWorker(string[] args, int timeoutSeconds)
    {
        var start = new ProcessStartInfo(Worker) { CreateNoWindow = true, UseShellExecute = false,
            RedirectStandardOutput = true, WorkingDirectory = Path.GetDirectoryName(Worker)! };
        foreach (var arg in args) start.ArgumentList.Add(arg);
        using var process = new Process { StartInfo = start };
        if (!process.Start()) return null;
        var output = process.StandardOutput.ReadToEndAsync();
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(timeoutSeconds));
        try { await process.WaitForExitAsync(timeout.Token); }
        catch (OperationCanceledException) { if (!process.HasExited) process.Kill(true); return null; }
        return process.ExitCode == 0 ? (await output).Trim() : null;
    }

    // Scope the durable acknowledgement to this installation's device credential.
    internal static string Outbox(string directory, string token)
    {
        var key = SHA256.HashData(System.Text.Encoding.UTF8.GetBytes(token));
        return Path.Combine(directory,"clover-"+Convert.ToHexString(key)+".bin");
    }

    internal static void Save(string file, CloverResult result)
    {
        var encrypted = ProtectedData.Protect(JsonSerializer.SerializeToUtf8Bytes(result),null,DataProtectionScope.CurrentUser);
        File.WriteAllBytes(file+".new",encrypted);
        File.Move(file+".new",file,true);
    }

    internal static CloverResult Load(string file) => JsonSerializer.Deserialize<CloverResult>(
        ProtectedData.Unprotect(File.ReadAllBytes(file),null,DataProtectionScope.CurrentUser))!;
}
