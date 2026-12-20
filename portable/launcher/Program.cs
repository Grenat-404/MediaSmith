using System;
using System.IO;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Drawing;
using System.Windows.Forms;
using System.Collections.Generic;
using System.Text;
using System.Web.Script.Serialization;
using System.Threading;
using System.Security.Cryptography;
using System.Net;
using System.Reflection;
using Map = System.Collections.Generic.Dictionary<string, object>;

[assembly: AssemblyTitle("MediaSmith Portable Edition")]
[assembly: AssemblyVersion("0.1.0.0")]
[assembly: AssemblyProduct("MediaSmith")]
[assembly: AssemblyCompany("Grenat-404")]

namespace MediaSmith {
static class Program {
    public static string Root = Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory);
    public static EventWaitHandle Activate;
    [STAThread]
    static void Main() {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try {
            string key;
            using (var sha = SHA256.Create())
                key = "Local\\MediaSmith-" + BitConverter.ToString(sha.ComputeHash(Encoding.Unicode.GetBytes(Root.ToUpperInvariant())));
            bool primary;
            using (Activate = new EventWaitHandle(false, EventResetMode.AutoReset, key, out primary)) {
                if (!primary) { Activate.Set(); return; }
                string data = Path.Combine(Root, "data");
                Directory.CreateDirectory(data);
                if ((File.GetAttributes(data) & FileAttributes.ReparsePoint) != 0) throw new IOException();
                using (var file = File.Open(Path.Combine(data, ".station.lock"), FileMode.OpenOrCreate,
                                            FileAccess.ReadWrite, FileShare.None))
                using (var station = new Station()) Application.Run(station);
            }
        } catch (Exception) {
            MessageBox.Show("Dossier indisponible, en lecture seule ou déjà utilisé.\nFolder unavailable, read-only or in use.",
                            "MediaSmith", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}

// The process is waiting on its private stdin before it may start any children.
// This unnamed Windows job contains only that process and its descendants.
sealed class ProcessGroup : IDisposable {
    [DllImport("kernel32.dll")] static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int type, IntPtr info, uint length);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    private IntPtr handle;
    public void Attach(Process p) {
        handle = CreateJobObject(IntPtr.Zero, null);
        // JOBOBJECT_EXTENDED_LIMIT_INFORMATION, Windows x64, LimitFlags at byte 16.
        var bytes = new byte[144];
        BitConverter.GetBytes(0x2000).CopyTo(bytes,16); // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        var info = Marshal.AllocHGlobal(bytes.Length);
        try {
            Marshal.Copy(bytes,0,info,bytes.Length);
            if (handle == IntPtr.Zero || !SetInformationJobObject(handle,9,info,(uint)bytes.Length)
                || !AssignProcessToJobObject(handle,p.Handle)) throw new IOException();
        } finally { Marshal.FreeHGlobal(info); }
    }
    public void Dispose() {
        if (handle != IntPtr.Zero) { CloseHandle(handle); handle = IntPtr.Zero; }
    }
}

class Station : Form {
    public static Color Acid = Color.FromArgb(194,255,0), Ink = Color.FromArgb(244,242,233),
      Background = Color.FromArgb(8,9,10), PanelColor = Color.FromArgb(22,25,30), Line = Color.FromArgb(72,79,85);
    readonly Label engine = new Label(), storage = new Label(), server = new Label(), tasks = new Label();
    readonly Label status = new Label(), note = new Label();
    readonly Button open = new Button(), output = new Button(), options = new Button(), stop = new Button();
    readonly NotifyIcon tray = new NotifyIcon();
    readonly ProcessGroup group = new ProcessGroup();
    readonly Process process = new Process();
    readonly System.Windows.Forms.Timer pulse = new System.Windows.Forms.Timer();
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    Map values, defaults;
    bool ready, closing, stopped, starting = true, english, exiting, failed;
    string folder = "", origin = "", cpu = "CPU", fs = "";
    int count;
    double free;
    string L(string fr, string en) { return english ? en : fr; }
    static string Str(Map m, string key) { return m.ContainsKey(key) ? Convert.ToString(m[key]) : ""; }
    public static void Style(Button b, bool primary) {
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderColor = primary ? Acid : Line;
        b.FlatAppearance.MouseOverBackColor = primary ? Color.FromArgb(217,255,102) : Color.FromArgb(49,56,61);
        b.BackColor = primary ? Acid : PanelColor;
        b.ForeColor = primary ? Background : Ink;
        b.Font = new Font("Segoe UI", 10, FontStyle.Bold);
        b.Cursor = Cursors.Hand;
    }
    public Station() {
        Text = "MediaSmith Portable";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoScaleDimensions = new SizeF(96,96);
        MaximizeBox = false;
        BackColor = Background;
        ForeColor = Ink;
        ClientSize = new Size(486,466);
        DoubleBuffered = true;
        Controls.Add(new PictureBox {Bounds = new Rectangle(25,26,48,48), Image = Icon.ToBitmap(), SizeMode = PictureBoxSizeMode.Zoom});
        Controls.Add(new Label {Bounds = new Rectangle(82,17,298,45), Text = "MEDIASMITH",
                                Font = new Font("Segoe UI", 22,FontStyle.Bold)});
        Controls.Add(new Label {Bounds = new Rectangle(86,61,340,23), Text = "PORTABLE EDITION   /   WIN 64",
                                ForeColor = Acid, Font = new Font("Consolas", 10,FontStyle.Bold)});
        int y = 104;
        foreach (var label in new[] {status,server,engine,storage,tasks}) {
            label.SetBounds(25,y,436,27);
            label.Font = new Font("Consolas",11,FontStyle.Bold);
            label.TextAlign = ContentAlignment.MiddleLeft;
            Controls.Add(label); y += 28;
        }
        note.SetBounds(25,250,436,44);
        note.Font = new Font("Segoe UI",9);
        note.ForeColor = Color.FromArgb(215,187,255);
        Controls.Add(note);
        open.SetBounds(25,302,436,49);
        output.SetBounds(25,360,211,38);
        options.SetBounds(246,360,215,38);
        stop.SetBounds(25,408,436,38);
        foreach (Button b in new[] {open,output,options,stop}) { Style(b,b==open); Controls.Add(b); }
        open.Click += delegate { Send(new {action="open"}); };
        output.Click += delegate { OpenFolder(); };
        options.Click += delegate { Settings(); };
        stop.Click += delegate { AskStop(); };
        AcceptButton = open;
        tray.Icon = Icon; tray.Text = "MediaSmith Portable";
        tray.DoubleClick += delegate { Restore(); };
        Resize += delegate {
            if (WindowState == FormWindowState.Minimized && tray.Visible && !closing) Hide();
        };
        pulse.Interval=400;
        pulse.Tick += delegate {
            if (Program.Activate.WaitOne(0)) {
                Restore();
                if (ready && !closing && (bool)values["openBrowser"]) Send(new {action="open"});
            }
        };
        RefreshText();
        Shown += delegate { Start(); };
    }
    protected override void OnPaint(PaintEventArgs e) {
        base.OnPaint(e);
        float zoom = e.Graphics.DpiX / 96f;
        e.Graphics.ScaleTransform(zoom,zoom);
        using (var pen = new Pen(Line)) e.Graphics.DrawLine(pen,25,91,460,91);
        using (var pen = new Pen(Acid,6))
            for (int i=0;i<5;i++) e.Graphics.DrawLine(pen,390+i*12,43,400+i*12,27);
    }
    void RefreshText() {
        bool enabled = ready && !closing && !failed;
        open.Enabled = options.Enabled = output.Enabled = enabled;
        stop.Enabled = !starting;
        open.Text = L("OUVRIR MEDIASMITH","OPEN MEDIASMITH");
        output.Text = L("Dossier de sortie","Output folder");
        options.Text = L("Paramètres","Settings");
        stop.Text = failed ? L("Fermer","Close") : closing ? L("Annuler les tâches et arrêter","Cancel tasks and stop") :
            L("Arrêter MediaSmith","Stop MediaSmith");
        status.ForeColor = failed ? Color.Salmon : Acid;
        status.Text = "■  " + (failed ? L("ÉCHEC","ERROR") : closing ? L("ARRÊT EN COURS","STOPPING") :
            ready ? L("STATION PRÊTE","STATION READY") : L("INITIALISATION…","STARTING…"));
        server.Text = L("SERVEUR LOCAL","LOCAL SERVER").PadRight(17) + origin;
        engine.Text = L("MOTEUR MÉDIA","MEDIA ENGINE").PadRight(17) + (ready ? "FFmpeg  /  " + cpu : "…");
        storage.Text = L("ESPACE LIBRE","FREE SPACE").PadRight(17) + (free/1024).ToString("N1") + L(" Gio  /  "," GiB  /  ") + fs;
        tasks.Text = L("TÂCHES ACTIVES","ACTIVE TASKS").PadRight(17) + count;
        if (ready) Text = "MediaSmith Portable — " + origin;
    }
    void Menus() {
        english = Str(values,"language")=="en";
        RefreshText();
        var menu = new ContextMenuStrip();
        menu.Items.Add(open.Text,null,delegate { if (ready && !closing) Send(new {action="open"}); });
        menu.Items.Add(output.Text,null,delegate { OpenFolder(); });
        menu.Items.Add(options.Text,null,delegate { Settings(); });
        menu.Items.Add(L("Voir les traitements","Show task status"),null,delegate { Restore(); });
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(stop.Text,null,delegate { AskStop(); });
        menu.Items.Add(L("Quitter","Quit"),null,delegate { AskStop(); });
        var old = tray.ContextMenuStrip;
        tray.ContextMenuStrip=menu;
        if (old!=null) old.Dispose();
        tray.Visible=(bool)values["tray"];
    }
    void Restore() { Show(); WindowState=FormWindowState.Normal; Activate(); }
    void Start() {
        try {
            var info = new ProcessStartInfo(Path.Combine(Program.Root,@"runtime\python\python.exe"),"-B -X utf8 -m portable_host");
            info.WorkingDirectory = Program.Root;
            info.UseShellExecute=false; info.CreateNoWindow=true;
            info.RedirectStandardInput=info.RedirectStandardOutput=info.RedirectStandardError=true;
            info.StandardOutputEncoding = Encoding.UTF8;
            // Do not pass server settings, credentials or developer tools to the portable profile.
            info.EnvironmentVariables.Clear();
            foreach (string key in new[] {"SystemRoot","WINDIR","SystemDrive","COMSPEC","LOCALAPPDATA","APPDATA",
                                          "USERPROFILE","PROGRAMDATA","ProgramFiles","ProgramFiles(x86)","ProgramW6432"}) {
                string value = Environment.GetEnvironmentVariable(key);
                if (value != null) info.EnvironmentVariables[key] = value;
            }
            info.EnvironmentVariables["PATH"] = Environment.SystemDirectory;
            process.StartInfo=info;
            process.OutputDataReceived += delegate(object sender,DataReceivedEventArgs a) {
                if (a.Data!=null && !IsDisposed) BeginInvoke(new Action<string>(Message),a.Data);
            };
            process.ErrorDataReceived += delegate { }; // Never log paths, handoffs or media metadata.
            process.Start();
            group.Attach(process);
            process.BeginOutputReadLine(); process.BeginErrorReadLine();
            byte[] hello = Encoding.ASCII.GetBytes("MediaSmith Portable\n");
            process.StandardInput.BaseStream.Write(hello,0,hello.Length);
            process.StandardInput.BaseStream.Flush();
            pulse.Start();
            ThreadPool.QueueUserWorkItem(delegate {
                process.WaitForExit();
                if (!IsDisposed) BeginInvoke(new Action(Exited));
            });
        } catch { try { process.StandardInput.Close(); } catch { } Failure("Windows / Python"); }
    }
    void Send(object message) {
        try {
            // Write UTF-8 bytes directly, independent of the Windows ANSI code page.
            byte[] data = Encoding.UTF8.GetBytes(json.Serialize(message)+"\n");
            process.StandardInput.BaseStream.Write(data,0,data.Length);
            process.StandardInput.BaseStream.Flush();
        } catch { Failure("IPC"); }
    }
    void Failure(string kind) {
        starting=false; failed=true; ready=false;
        group.Dispose();
        Restore();
        note.Text = kind + "  /  " + L("Vérifiez les fichiers, l’espace libre et les droits en écriture. Redémarrez.",
                                      "Check the files, free space and write permissions. Restart.");
        if (kind.StartsWith("engines") || kind.StartsWith("dependencies"))
            note.Text=L("Composant manquant ou illisible. Extrayez à nouveau l’archive complète.",
                        "Missing or unreadable component. Extract the entire archive again.");
        if (kind.StartsWith("storage"))
            note.Text=L("Stockage indisponible. Vérifiez la réserve, le support et les droits en écriture.",
                        "Storage unavailable. Check your drive, free space reserve and write permissions.");
        RefreshText();
    }
    void Exited() {
        if (!stopped || process.ExitCode!=0) { if (!failed) Failure("Worker / Python"); return; }
        exiting=true;
        tray.Visible=false;
        Restore();
        MessageBox.Show(this,L("MediaSmith est arrêté. Après fermeture de cette fenêtre, utilisez Éjecter dans Windows.",
                                "MediaSmith has stopped. Once this window closes, use Eject in Windows."),
                        "MediaSmith",MessageBoxButtons.OK,MessageBoxIcon.Information);
        Close();
    }
    void OpenFolder() {
        try { if (Directory.Exists(folder)) Process.Start(new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe"),"\""+folder+"\"") {UseShellExecute=true}); }
        catch { note.Text=L("Dossier inaccessible.","Folder unavailable."); }
    }
    void Settings() {
        if (!ready || closing) return;
        Restore();
        using (var form = new Preferences(values,defaults)) {
            if (form.ShowDialog(this)==DialogResult.OK) {
                Send(new {action="preferences",values=form.Result});
                note.Text=L("Redémarrez pour appliquer les réglages des moteurs et du stockage.",
                            "Restart to apply storage and engine settings.");
            }
        }
    }
    void AskStop() {
        if (failed) { exiting=true; Close(); return; }
        if (!ready) return;
        bool cancel=closing;
        if (count>0 && !closing) {
            var choice=MessageBox.Show(this,L("Attendre la fin des traitements ?\nOui — attendre\nNon — annuler les traitements\nAnnuler — rester ouvert",
                "Wait for work to finish?\nYes — wait\nNo — cancel work\nCancel — keep running"),
                "MediaSmith",MessageBoxButtons.YesNoCancel,MessageBoxIcon.Question);
            if (choice==DialogResult.Cancel) return;
            cancel=choice==DialogResult.No;
        }
        closing=true;
        RefreshText();
        Send(new {action=cancel?"cancel":"stop"});
    }
    protected override void OnFormClosing(FormClosingEventArgs e) {
        if (!exiting) { e.Cancel=true; if (!starting) BeginInvoke(new Action(AskStop)); return; }
        pulse.Stop(); tray.Dispose(); group.Dispose(); process.Dispose();
        base.OnFormClosing(e);
    }
    void Message(string line) {
        Map data;
        try { data = json.Deserialize<Map>(line); } catch { return; }
        string action = Str(data,"event");
        switch(action) {
          case "ready":
            origin=Str(data,"origin"); cpu=Str(data,"encoder"); fs=Str(data,"fs");
            free=Convert.ToDouble(data["free"]); defaults=(Map)data["defaults"];
            starting=false; ready=true;
            goto case "preferences";
          case "preferences":
            folder=Str(data,"output"); values=(Map)data["values"]; Menus();
            if(action=="ready") {
                if (fs=="FAT32" || fs=="FAT") note.Text=L("FAT32 · Maximum 4 Gio moins un octet. Préférez exFAT ou NTFS.",
                                                             "FAT32 · 4 GiB minus one byte. Prefer exFAT or NTFS.");
                else if (note.Text=="") note.Text=L("Fermer le navigateur laisse les traitements actifs.",
                                                      "Closing your browser leaves jobs running.");
                if((bool)values["updates"]) ThreadPool.QueueUserWorkItem(delegate { CheckUpdate(); });
            }
            break;
          case "open":
            string url=Str(data,"url");
            if (url.StartsWith(origin+"/portable/start/#",StringComparison.Ordinal) && origin.StartsWith("http://127.0.0.1:")) {
                try { Process.Start(new ProcessStartInfo(url) {UseShellExecute=true}); }
                catch { note.Text=L("Vérifiez le navigateur par défaut, puis cliquez sur Ouvrir.",
                                    "Check the default browser, then click Open."); }
            }
            break;
          case "status":
            count=Convert.ToInt32(data["count"]); free=Convert.ToDouble(data["free"]); RefreshText(); break;
          case "dialog":
            Restore();
            string selected=null;
            if (Str(data,"kind")=="select") {
                using(var dialog=new OpenFileDialog {RestoreDirectory=true,CheckFileExists=true,Multiselect=false}) {
                    if(dialog.ShowDialog(this)==DialogResult.OK) selected=dialog.FileName;
                }
            } else selected=Preferences.SelectFolder(this);
            Send(new {action="dialog",id=Str(data,"id"),path=selected});
            break;
          case "settings": Settings(); break;
          case "stopped": stopped=true; break;
          case "warning": note.Text=L("Dossier indisponible. Vérifiez les paramètres avant l’export.",
                                       "Folder unavailable. Check your settings before exporting.");break;
          case "error": Failure(Str(data,"kind")+" / "+Str(data,"reason")); break;
        }
    }
    void CheckUpdate() {
        try {
            var request=(HttpWebRequest)WebRequest.Create("https://api.github.com/repos/Grenat-404/MediaSmith/releases?per_page=20");
            request.UserAgent="MediaSmith-Portable/0.1"; request.Timeout=5000; request.AllowAutoRedirect=false;
            using(var response=request.GetResponse())
            using(var reader=new StreamReader(response.GetResponseStream())) {
                foreach(var release in new JavaScriptSerializer().Deserialize<Map[]>(reader.ReadToEnd())) {
                    string tag=Str(release,"tag_name");
                    Version next;
                    if(tag.StartsWith("portable-v") && Version.TryParse(tag.Substring(10),out next) &&
                       next > new Version(0,1,0) && !IsDisposed) {
                        BeginInvoke(new Action(delegate { note.Text=L("Version disponible sur GitHub · ","Available on GitHub · ")+tag; }));
                        break;
                    }
                }
            }
        } catch (WebException) { } catch (IOException) { } catch (ArgumentException) { } catch (InvalidOperationException) { }
    }
}
}
