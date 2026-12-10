// C#, PreviewIpcCheck.cs, .NET Framework 4.8 x64: private desktop IPC only.
using System;
using System.Collections.Generic;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using Viso;

internal static class PreviewIpcCheck
{
    private static void Require(bool condition, string message)
    {
        if (!condition) throw new InvalidOperationException(message);
    }

    public static int Main(string[] args)
    {
        string fixture = Path.GetFullPath(args[0]);
        var frames = new List<int>();
        using (var decoding = new ManualResetEventSlim())
        using (var ready = new ManualResetEventSlim())
        using (var newest = new ManualResetEventSlim())
        using (var client = new EngineClient(fixture, true, fixture))
        {
            client.Event += delegate(Dictionary<string, object> message) {
                if (message.Text("event") != "preview") return;
                int frame = (int)message.Number("frame");
                lock (frames) { frames.Add(frame); }
                if (frame == 1) {
                    decoding.Set();
                    ready.Wait(5000);
                }
                if (frame == 100) newest.Set();
            };
            try {
                Task first = client.Send("first");
                Require(decoding.Wait(2000), "First preview did not begin processing.");
                Require(first.Wait(2000), "Control reply waited behind a blocked preview decoder.");
                var burst = client.Send("burst");
                Require(burst.Wait(2000) && burst.Result.Flag("complete"), "No reply after preview burst.");
                lock (frames) { Require(frames.Count == 1, "More than one decode ran at once."); }
                ready.Set();
                Require(newest.Wait(2000), "Newest pending preview was not processed.");
                lock (frames) {
                    Require(frames.Count == 2 && frames[0] == 1 && frames[1] == 100,
                            "Preview burst was not reduced to the newest frame.");
                }
            } finally { ready.Set(); }
        }
        Console.WriteLine("PASS: control replies during blocked preview; 100 frames coalesced to first + latest.");
        return 0;
    }
}
