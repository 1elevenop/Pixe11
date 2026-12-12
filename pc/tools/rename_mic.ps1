# Renames the microphone Pixe11 feeds (VB-Cable's recording side, "CABLE Output") so call apps list it as
# "Pixe11 Microphone (VB-Audio Virtual Cable)". -Restore puts "CABLE Output" back; -List only shows the match.
#   - Changes only that capture endpoint's description, the way Windows Sound settings' rename does, so it
#     applies at once and for every app. The playback side "CABLE Input" (where Pixe11 plays) is never touched.
#   - Reinstalling or updating VB-Cable recreates the endpoint as "CABLE Output": run this again.
#   - Asks for admin rights (UAC) only if Windows refuses the change without them.
#
#   powershell -ExecutionPolicy Bypass -File pc\tools\rename_mic.ps1 [-Name "Pixe11 Microphone"] [-Restore] [-List]
param([string]$Name = 'Pixe11 Microphone', [switch]$Restore, [switch]$List, [string]$Log)
$ErrorActionPreference = 'Stop'
$Original = 'CABLE Output'
$Legacy = 'EyeX1 Microphone'  # the name this script gave before the app became Pixe11
$Cable = 'VB-Audio Virtual Cable'

Add-Type -Language CSharp -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

namespace Pixe11Mic {
    [StructLayout(LayoutKind.Sequential)]
    public struct PropertyKey { public Guid fmtid; public uint pid;
        public PropertyKey(string g, uint p) { fmtid = new Guid(g); pid = p; } }

    // PROPVARIANT: vt + 3 reserved words, then the value at offset 8; 24 bytes on x64.
    [StructLayout(LayoutKind.Explicit, Size = 24)]
    public struct PropVariant { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr p; }

    [ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore {
        void GetCount(out uint n);
        void GetAt(uint i, out PropertyKey key);
        void GetValue(ref PropertyKey key, out PropVariant v);
        void SetValue(ref PropertyKey key, ref PropVariant v);
        void Commit();
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice {
        void Activate(ref Guid iid, uint ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o);
        void OpenPropertyStore(uint access, out IPropertyStore store);
        void GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
        void GetState(out uint state);
    }

    [ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceCollection { void GetCount(out uint n); void Item(uint i, out IMMDevice d); }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator {
        void EnumAudioEndpoints(int flow, uint mask, out IMMDeviceCollection c);
    }

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator {}

    public class Endpoint { public string Id, Desc, Iface, Friendly; }

    public static class Mic {
        [DllImport("ole32.dll")] static extern int PropVariantClear(ref PropVariant v);
        static PropertyKey DeviceDesc = new PropertyKey("a45c254e-df1c-4efd-8020-67d146a850e0", 2);
        static PropertyKey FriendlyName = new PropertyKey("a45c254e-df1c-4efd-8020-67d146a850e0", 14);
        static PropertyKey IfaceName = new PropertyKey("026e516e-b814-414b-83cd-856d6fef4822", 2);

        static string Get(IPropertyStore s, PropertyKey k) {
            PropVariant v; s.GetValue(ref k, out v);
            try { return v.vt == 31 ? Marshal.PtrToStringUni(v.p) : null; }   // VT_LPWSTR
            finally { PropVariantClear(ref v); }
        }

        static IMMDevice Find(string id) {
            IMMDeviceCollection c;
            ((IMMDeviceEnumerator)new MMDeviceEnumerator()).EnumAudioEndpoints(1, 0xF, out c);  // eCapture, all states
            uint n; c.GetCount(out n);
            for (uint i = 0; i < n; i++) {
                IMMDevice d; c.Item(i, out d);
                string did; d.GetId(out did);
                if (did == id) return d;
            }
            throw new InvalidOperationException("endpoint gone: " + id);
        }

        // Capture endpoints of the given interface (e.g. "VB-Audio Virtual Cable"), read only.
        public static List<Endpoint> Capture(string iface) {
            var list = new List<Endpoint>();
            IMMDeviceCollection c;
            ((IMMDeviceEnumerator)new MMDeviceEnumerator()).EnumAudioEndpoints(1, 0xF, out c);
            uint n; c.GetCount(out n);
            for (uint i = 0; i < n; i++) {
                IMMDevice d; c.Item(i, out d);
                IPropertyStore s; d.OpenPropertyStore(0, out s);   // STGM_READ
                var e = new Endpoint { Desc = Get(s, DeviceDesc), Iface = Get(s, IfaceName), Friendly = Get(s, FriendlyName) };
                d.GetId(out e.Id);
                if (e.Iface == iface) list.Add(e);
            }
            return list;
        }

        // Sets only the description; Windows shows "<desc> (<interface>)". Returns the new friendly name.
        public static string SetDesc(string id, string desc) {
            IPropertyStore s; Find(id).OpenPropertyStore(2, out s);   // STGM_READWRITE
            var v = new PropVariant { vt = 31, p = Marshal.StringToCoTaskMemUni(desc) };
            try { s.SetValue(ref DeviceDesc, ref v); s.Commit(); }
            finally { PropVariantClear(ref v); }
            IPropertyStore r; Find(id).OpenPropertyStore(0, out r);
            return Get(r, FriendlyName);
        }
    }
}
'@

function Invoke-Elevated {
    $Log = Join-Path $env:TEMP "pixe11-rename-mic-$PID.log"
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Name', "`"$Name`"",
                 '-Log', "`"$Log`"")
    if ($Restore) { $argList += '-Restore' }
    $p = Start-Process powershell -Verb RunAs -ArgumentList $argList -Wait -PassThru
    if (Test-Path $Log) { Get-Content $Log; Remove-Item $Log -Force }
    exit $p.ExitCode
}

if ($Log) { Start-Transcript -Path $Log -Force | Out-Null }
$code = 0
try {
    $target = if ($Restore) { $Original } else { $Name.Trim() }
    if (-not $target) { throw 'empty -Name' }
    $all = [Pixe11Mic.Mic]::Capture($Cable)
    # Only the cable's own recording endpoint: "CABLE Output", or one this script already renamed.
    $match = @($all | Where-Object { $_.Desc -eq $Original -or $_.Desc -eq $Legacy -or $_.Desc -eq $Name -or $_.Desc -eq $target })
    foreach ($e in $all) { Write-Output ("{0} {1}" -f ($(if ($match -contains $e) { '*' } else { ' ' })), $e.Friendly) }
    if ($match.Count -ne 1) {
        throw "expected exactly one '$Original' recording device of $Cable, found $($match.Count): nothing changed"
    }
    $e = $match[0]
    if ($List) { Write-Output "would rename: $($e.Friendly) [$($e.Id)]" }
    elseif ($e.Desc -eq $target) { Write-Output "already named: $($e.Friendly)" }
    else {
        try { $now = [Pixe11Mic.Mic]::SetDesc($e.Id, $target) }
        catch [UnauthorizedAccessException] {
            $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
            if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw }
            Write-Output 'Windows needs admin rights for this: asking (UAC)...'
            if ($Log) { Stop-Transcript | Out-Null }
            Invoke-Elevated
        }
        Write-Output "renamed: $($e.Friendly) -> $now"
        Write-Output 'Restart Pixe11 and your call app to see the new name.'
    }
} catch {
    Write-Output "ERROR: $_"
    $code = 1
} finally {
    if ($Log) { Stop-Transcript | Out-Null }
}
exit $code
