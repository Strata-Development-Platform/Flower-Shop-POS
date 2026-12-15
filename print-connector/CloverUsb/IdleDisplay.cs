// This worker owns USB only while idle. Closing stdin stops it before a sale or lookup.
using System;
using System.Threading;
using com.clover.remotepay.sdk;
using StatusRequest = com.clover.remotepay.transport.RetrieveDeviceStatusRequest;

internal sealed class IdleDisplay : DefaultCloverConnectorListener
{
    private const string ActionName = "com.stratadevplatform.flowershop.display.IDLE";
    private readonly ICloverConnector connector;
    private readonly string merchant, serial, payload;
    private readonly ManualResetEventSlim stop = new ManualResetEventSlim();
    private int connected, requested;

    private IdleDisplay(ICloverConnector connector, string merchant, string serial, string payload)
        : base(connector)
    {
        this.connector = connector;
        this.merchant = merchant;
        this.serial = serial;
        this.payload = payload;
    }

    public override void OnDeviceReady(MerchantInfo info)
    {
        if (info?.merchantID != merchant || info.Device?.Serial != serial) { stop.Set(); return; }
        if (Interlocked.Exchange(ref connected, 1) != 0 || stop.IsSet) return;
        connector.RetrieveDeviceStatus(new StatusRequest { sendLastMessage = false });
    }

    private static CustomActivityRequest RequestFor(RetrieveDeviceStatusResponse status, string payload)
    {
        if (status?.Success != true || status.State != ExternalDeviceState.IDLE ||
            !string.IsNullOrEmpty(status.Data?.ExternalPaymentId) ||
            !string.IsNullOrEmpty(status.Data?.CustomActivityId)) return null;
        return new CustomActivityRequest { Action = ActionName, Payload = payload, NonBlocking = true };
    }

    public override void OnRetrieveDeviceStatusResponse(RetrieveDeviceStatusResponse response)
    {
        if (connected == 0 || stop.IsSet || Interlocked.Exchange(ref requested, 1) != 0) return;
        var request = RequestFor(response, payload);
        if (request == null) { stop.Set(); return; }
        connector.StartCustomActivity(request);
    }

    public override void OnCustomActivityResponse(CustomActivityResponse response)
    {
        if (response?.Success != true) stop.Set();
    }

    // Only the transaction worker can respond to payment requests.
    public override void OnConfirmPaymentRequest(ConfirmPaymentRequest request) { stop.Set(); }
    public override void OnVerifySignatureRequest(VerifySignatureRequest request) { stop.Set(); }
    public override void OnDeviceDisconnected() { stop.Set(); }

    internal static int Run(string[] args)
    {
        var payload = Console.ReadLine();
        if (string.IsNullOrEmpty(payload) || payload.Length > 36000) return 2;
        ICloverConnector device = null;
        try
        {
            device = CloverConnectorFactory.CreateUsbConnector(args[1], "Flower Shop POS", args[4]);
            var listener = new IdleDisplay(device, args[2], args[3], payload);
            device.AddCloverConnectorListener(listener);
            // Console.In is synchronized on .NET Framework, including its async methods.
            new Thread(() => {
                try { Console.ReadLine(); }
                finally { listener.stop.Set(); }
            }) { IsBackground = true }.Start();
            device.InitializeConnection();
            listener.stop.Wait();
        }
        finally
        {
            device?.Dispose();
        }
        return 0;
    }

    internal static bool SelfTest()
    {
        var prompt = new IdleDisplay(null, "shop", "serial", "test");
        prompt.OnConfirmPaymentRequest(null);
        if (!prompt.stop.IsSet) return false;
        prompt = new IdleDisplay(null, "shop", "serial", "test");
        prompt.OnVerifySignatureRequest(null);
        if (!prompt.stop.IsSet) return false;
        prompt = new IdleDisplay(null, "shop", "serial", "test");
        prompt.OnDeviceReady(new MerchantInfo { merchantID = "other" });
        if (!prompt.stop.IsSet) return false;
        var state = new RetrieveDeviceStatusResponse { Success = true };
        foreach (ExternalDeviceState value in Enum.GetValues(typeof(ExternalDeviceState)))
        {
            state.State = value;
            var request = RequestFor(state, "test");
            if (value == ExternalDeviceState.IDLE)
            {
                if (request == null || request.Action != ActionName || request.Payload != "test" ||
                    !request.NonBlocking) return false;
            }
            else if (request != null) return false;
        }
        state.State = ExternalDeviceState.IDLE;
        state.Data = new ExternalDeviceStateData { ExternalPaymentId = "active" };
        if (RequestFor(state, "test") != null) return false;
        state.Data = new ExternalDeviceStateData { CustomActivityId = "active" };
        if (RequestFor(state, "test") != null) return false;
        state.Data = null;
        state.Success = false;
        return RequestFor(state, "test") == null;
    }
}
