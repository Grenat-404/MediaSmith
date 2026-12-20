using System;
using System.IO;
using System.Drawing;
using System.Windows.Forms;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using Map = System.Collections.Generic.Dictionary<string, object>;

namespace MediaSmith {
class Preferences : Form {
    readonly bool english;
    readonly TableLayoutPanel table = new TableLayoutPanel();
    readonly Dictionary<string,Control> fields = new Dictionary<string,Control>();
    public Map Result = new Map();
    string L(string fr,string en) { return english ? en : fr; }
    [DllImport("shell32.dll")] static extern int SHGetKnownFolderPath(ref Guid id, uint flags, IntPtr token, out IntPtr path);
    static string Downloads() {
        var id = new Guid("374DE290-123F-4565-9164-39C4925E467B");
        IntPtr ptr;
        if(SHGetKnownFolderPath(ref id,0,IntPtr.Zero,out ptr)!=0) return null;
        try { return Marshal.PtrToStringUni(ptr); } finally { Marshal.FreeCoTaskMem(ptr); }
    }
    public static string SelectFolder(Form owner) {
        using(var dialog=new FolderBrowserDialog()) {
            return dialog.ShowDialog(owner)==DialogResult.OK ? dialog.SelectedPath : null;
        }
    }
    void Add(string key, string label, Control field) {
        int row=table.RowCount++;
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.Controls.Add(new Label {Text=label, AutoSize=true, Anchor=AnchorStyles.Left, Margin=new Padding(8,10,5,10)},0,row);
        field.Dock=DockStyle.Fill;
        field.AccessibleName=label;
        field.Margin=new Padding(5,6,8,6);
        field.BackColor=Station.PanelColor;
        field.ForeColor=Station.Ink;
        table.Controls.Add(field,1,row);
        fields[key]=field;
    }
    void Toggle(string key, string label) { Add(key,label,new CheckBox {Text=L("Activer","Enable"),AutoSize=true}); }
    void Number(string key, string label, int low, int high) {
        Add(key,label,new NumericUpDown {Minimum=low, Maximum=high});
    }
    Button ActionButton(string text) {
        var button=new Button {Text=text,AutoSize=true,Height=35};
        Station.Style(button,false);
        return button;
    }
    void DirectoryField(string key, string label, bool output) {
        var panel=new FlowLayoutPanel {AutoSize=true, WrapContents=true};
        var text=new TextBox {Width=282,ReadOnly=true,BackColor=Station.Background,ForeColor=Station.Acid,AccessibleName=label};
        var choose=ActionButton(L("Choisir…","Choose…"));
        choose.Click+=delegate { var path=SelectFolder(this); if(path!=null) text.Text=path; };
        var reset=ActionButton(output?"USB / Downloads":"SSD / LocalAppData");
        reset.Click+=delegate { text.Text=output?"Downloads":""; };
        panel.Controls.AddRange(new Control[]{text,choose,reset});
        if(output) {
            var downloads=ActionButton(L("Téléchargements Windows","Windows Downloads"));
            downloads.Click+=delegate { var path=Downloads(); if(path!=null) text.Text=path; };
            panel.Controls.Add(downloads);
        }
        Add(key,label,panel);
        fields[key]=text;
    }
    void Fill(Map data) {
        foreach(var pair in fields) {
            var control=pair.Value;
            object value=data[pair.Key];
            if(control is CheckBox) ((CheckBox)control).Checked=(bool)value;
            else if(control is NumericUpDown) ((NumericUpDown)control).Value=Convert.ToDecimal(value);
            else if(control is ComboBox) ((ComboBox)control).SelectedIndex=(string)value=="en"?1:0;
            else control.Text=Convert.ToString(value);
        }
    }
    public Preferences(Map current,Map defaults) {
        english=(string)current["language"]=="en";
        Text="MediaSmith  /  "+L("Paramètres","Settings");
        Font=new Font("Segoe UI",10);
        BackColor=Station.Background; ForeColor=Station.Ink;
        StartPosition=FormStartPosition.CenterParent;
        Size=new Size(650,Math.Min(800,Screen.PrimaryScreen.WorkingArea.Height-35));
        MinimumSize=new Size(540,370);
        var scroll=new Panel {AutoScroll=true, Dock=DockStyle.Fill};
        table.ColumnCount=2; table.AutoSize=true; table.Dock=DockStyle.Top;
        table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,42));
        table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,58));
        var language=new ComboBox {DropDownStyle=ComboBoxStyle.DropDownList};
        language.Items.AddRange(new object[]{"Français","English"});
        Add("language",L("Langue","Language"),language);
        DirectoryField("output",L("Dossier de sortie","Output directory"),true);
        Toggle("performance",L("Mode performance sur SSD","Performance mode on SSD"));
        DirectoryField("temporary",L("Travail sur SSD (facultatif)","SSD workspace (optional)"),false);
        Number("workers",L("Traitements simultanés","Concurrent tasks"),1,4);
        Number("transfers",L("Envois simultanés","Parallel uploads"),1,4);
        Number("limit",L("Plafond par fichier (Mio)","Per-file limit (MiB)"),1,15360);
        Number("reserve",L("Réserve disque (Mio)","Free space reserve (MiB)"),64,65536);
        Toggle("openBrowser",L("Ouvrir le navigateur","Open browser at startup"));
        Toggle("tray",L("Réduire près de l’horloge","Minimize to tray"));
        Toggle("cleanup",L("Purge après 1 h au lieu de 24 h","Clean after 1 h instead of 24 h"));
        Toggle("hardware",L("Accélération H.264 si disponible","Hardware H.264 if available"));
        Toggle("direct",L("Liens HTTPS (Internet)","HTTPS links (Internet)"));
        Toggle("youtube","YouTube (Internet)");
        Toggle("updates",L("Rechercher les mises à jour (GitHub)","Check for updates (GitHub)"));
        Fill(current);
        scroll.Controls.Add(table);
        var actions=new FlowLayoutPanel {Dock=DockStyle.Bottom, AutoSize=true,Padding=new Padding(6)};
        var save=ActionButton(L("Enregistrer","Save")); Station.Style(save,true);
        save.Click+=delegate {
            foreach(var pair in fields) {
                var control=pair.Value;
                if(control is CheckBox) Result[pair.Key]=((CheckBox)control).Checked;
                else if(control is NumericUpDown) Result[pair.Key]=(int)((NumericUpDown)control).Value;
                else if(control is ComboBox) Result[pair.Key]=((ComboBox)control).SelectedIndex==1?"en":"fr";
                else Result[pair.Key]=control.Text;
            }
            DialogResult=DialogResult.OK;
        };
        var reset=ActionButton(L("Valeurs par défaut","Restore defaults"));
        reset.Click+=delegate { Fill(defaults); };
        var cancel=ActionButton(L("Annuler","Cancel")); cancel.DialogResult=DialogResult.Cancel;
        actions.Controls.AddRange(new Control[]{save,reset,cancel});
        Controls.Add(scroll); Controls.Add(actions);
        AcceptButton=save; CancelButton=cancel;
    }
}
}
