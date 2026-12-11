using System;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Threading;
using System.Text.RegularExpressions;
using com.clover.remotepay.sdk;
using com.clover.remotepay.transport;
using Payment = com.clover.sdk.v3.payments.Payment;

// The connector starts one SDK process per command. Only the narrow outcome is returned.
internal sealed class UsbListener : DefaultCloverConnectorListener
{
    private readonly ICloverConnector device;
    private readonly string action, id, merchant, serial;
    private readonly long cents;
    private readonly ManualResetEventSlim finished = new ManualResetEventSlim();
    private int started;
    private string result;

    private UsbListener(ICloverConnector device, string[] args, long cents) : base(device)
    {
        this.device = device;
        action = args[0]; id = args[1]; merchant = args[4]; serial = args[5];
        this.cents = cents;
    }

    private void Finish(string value)
    {
        if (Interlocked.CompareExchange(ref result, value, null) == null) finished.Set();
    }

    public override void OnDeviceReady(MerchantInfo info)
    {
        if (Interlocked.CompareExchange(ref started, 1, 0) != 0) return;
        if (info?.merchantID != merchant || info.Device?.Serial != serial)
        {
            Finish(action == "sale" ? "rejected" : "pending");
            return;
        }
        if (action == "lookup")
            device.RetrievePayment(new RetrievePaymentRequest { externalPaymentId = id });
        else
            device.Sale(new SaleRequest { ExternalId = id, Amount = cents, TipMode = TipMode.NO_TIP,
                AllowOfflinePayment = false, DisableCashback = true, DisableRestartTransactionOnFail = true });
    }

    private void PaymentResult(Payment payment)
    {
        if (payment == null || payment.externalPaymentId != id) { Finish("pending"); return; }
        if (payment.result.ToString() == "FAIL") { Finish("declined"); return; }
        if (payment.result.ToString() == "SUCCESS" && payment.amount == cents && !payment.offline &&
            payment.tipAmount.GetValueOrDefault() == 0 && payment.cashbackAmount == 0 &&
            !(payment.refunds?.Any() ?? false) && Regex.IsMatch(payment.id ?? "", "^[A-Za-z0-9]{13}$"))
            Finish("approved " + payment.id + " " + payment.amount.ToString(CultureInfo.InvariantCulture));
        else Finish("pending");
    }

    public override void OnSaleResponse(SaleResponse response)
    {
        if (action != "sale") return;
        if (response.Success || response.Payment != null) PaymentResult(response.Payment);
        else Finish(response.Result == ResponseCode.CANCEL ? "declined" : "pending");
    }

    public override void OnRetrievePaymentResponse(RetrievePaymentResponse response)
    {
        if (action != "lookup" || response.ExternalPaymentId != id) return;
        if (response.Success && response.QueryStatus.ToString() == "FOUND") PaymentResult(response.Payment);
        else Finish("pending");
    }

    public override void OnVerifySignatureRequest(VerifySignatureRequest request) { device.RejectSignature(request); }
    public override void OnConfirmPaymentRequest(ConfirmPaymentRequest request)
    {
        if (request.Challenges?.Count > 0) device.RejectPayment(request.Payment, request.Challenges[0]);
    }

    private static int Main(string[] args)
    {
        if (args.Length != 7 || (args[0] != "lookup" && args[0] != "sale") ||
            !Regex.IsMatch(args[1], "^[a-f0-9]{32}$") || !long.TryParse(args[2], out var amount) || amount <= 0)
            return 2;
        var output = Console.Out;
        Console.SetOut(TextWriter.Null);
        Console.SetError(TextWriter.Null);
        string outcome = "pending";
        try
        {
            var connector = CloverConnectorFactory.CreateUsbConnector(args[3], "Flower Shop POS", args[6]);
            var listener = new UsbListener(connector, args, amount);
            connector.AddCloverConnectorListener(listener);
            connector.InitializeConnection();
            if (listener.finished.Wait(TimeSpan.FromSeconds(120))) outcome = listener.result;
            else if (Interlocked.CompareExchange(ref listener.started,1,0) == 0 && args[0] == "sale")
                outcome = "rejected"; // Prevent a late DeviceReady from starting a sale.
        }
        catch (Exception) { }
        output.WriteLine(outcome);
        output.Flush();
        Environment.Exit(0); // End SDK device threads and release USB before the next command.
        return 0;
    }
}
