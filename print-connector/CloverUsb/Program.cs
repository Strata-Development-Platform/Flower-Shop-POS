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

    // Exercise the shipped SDK assemblies and the exact callback used after a card is presented.
    private static int CheckPaymentCallback()
    {
        const string reference = "0123456789abcdef0123456789abcdef";
        var command = new[] {"sale",reference,"1250","app","shop","mini","1"};
        var payment = new Payment { externalPaymentId=reference,id="ABCD123456789",amount=1250,
            result=com.clover.sdk.v3.payments.Result.SUCCESS };
        var response = new SaleResponse { Success=true,Payment=payment };
        var listener = new UsbListener(null,command,1250);
        listener.OnSaleResponse(response);
        if (listener.result != "approved ABCD123456789 1250") return 1;
        payment.amount = 1200;
        listener = new UsbListener(null,command,1250);
        listener.OnSaleResponse(response);
        return listener.result == "pending" ? 0 : 1;
    }

    private sealed class IdentityListener : DefaultCloverConnectorListener
    {
        internal readonly ManualResetEventSlim Ready = new ManualResetEventSlim();
        internal string Identity;
        // Identification owns no transaction. End the probe if the Mini reports an active payment.
        public override void OnConfirmPaymentRequest(ConfirmPaymentRequest request) { Ready.Set(); }

        internal IdentityListener(ICloverConnector connector) : base(connector) { }

        public override void OnDeviceReady(MerchantInfo info)
        {
            var serialNumber = info?.Device?.Serial;
            var merchantId = info?.merchantID;
            if (string.IsNullOrWhiteSpace(serialNumber) || string.IsNullOrWhiteSpace(merchantId)) return;
            Identity = "Mini serial: " + serialNumber + "   Merchant ID: " + merchantId;
            Ready.Set();
        }
    }

    private static int Identify(string remoteAppId)
    {
        var output = Console.Out;
        Console.SetOut(TextWriter.Null);
        Console.SetError(TextWriter.Null);
        int code = 1;
        try
        {
            var connector = CloverConnectorFactory.CreateUsbConnector(remoteAppId, "Flower Shop POS", "USB setup");
            var listener = new IdentityListener(connector);
            connector.AddCloverConnectorListener(listener);
            connector.InitializeConnection();
            if (listener.Ready.Wait(TimeSpan.FromSeconds(18)) && listener.Identity != null)
            {
                output.WriteLine(listener.Identity);
                output.Flush();
                code = 0;
            }
        }
        catch (Exception) { }
        Environment.Exit(code);
        return code;
    }

    private static int Main(string[] args)
    {
        if (args.Length == 2 && args[0] == "--identify" && !string.IsNullOrWhiteSpace(args[1])) return Identify(args[1]);
        if (args.Length == 1 && args[0] == "--self-test")
            return IdleDisplay.SelfTest() ? CheckPaymentCallback() : 1;
        if (args.Length == 5 && args[0] == "--idle")
        {
            try { Environment.Exit(IdleDisplay.Run(args)); }
            catch (Exception) { Environment.Exit(1); }
            return 0;
        }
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
