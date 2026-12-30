// The windows that the tests on real Windows operate. Built with the csc.exe that every Windows has.
//   TestForm.exe MODE LOG X Y
// Every event becomes a line in LOG: kind TAB name TAB text. The content of a text box is written to LOG.<name>.txt.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

public class TestForm : Form
{
    static string path;
    static readonly object gate = new object();
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SystemParametersInfo(uint what, uint a, IntPtr b, uint c);

    // Windows lets a program jump to the front only with this setting. (Mono, used to check this file, has no such function.)
    static void Unlock() { try { SystemParametersInfo(0x2001, 0, IntPtr.Zero, 2); } catch (EntryPointNotFoundException) { } }

    static void Log(string kind, string name, string text)
    {
        lock (gate) File.AppendAllText(path, kind + "\t" + name + "\t" + text.Replace("\r\n", "\\n").Replace("\n", "\\n").Replace("\t", "\\t") + "\n", new UTF8Encoding(false));
    }

    T Put<T>(T c, string name, int x, int y, int w, int h) where T : Control
    {
        c.Name = name; c.AccessibleName = name; c.SetBounds(x, y, w, h);
        c.MouseClick += delegate { Log("mouse", name, ""); };
        if (c is ButtonBase) { c.Text = name; c.Click += delegate { Log("click", name, ""); }; }
        if (c is TextBox)
        {
            // Written when the window has time for it, as other programs do: a file for every letter would be the slowest part of the test.
            bool news = false; Timer pen = new Timer(); pen.Interval = 15;
            pen.Tick += delegate { if (news) { news = false; File.WriteAllText(path + "." + name + ".txt", c.Text, new UTF8Encoding(false)); } };
            c.TextChanged += delegate { news = true; };
            pen.Start();
            c.KeyDown += delegate(object s, KeyEventArgs e) { if (e.KeyCode == Keys.Return) Log("enter", name, ""); };
        }
        Controls.Add(c);
        return c;
    }

    static void After(int ms, Action what)
    {
        Timer t = new Timer(); t.Interval = Math.Max(1, ms);
        t.Tick += delegate { t.Stop(); t.Dispose(); what(); };
        t.Start();
    }

    // As busy as a program that saves or loads something: keys and pastes have to wait.
    protected override void WndProc(ref Message m)
    {
        if (m.Msg == 0x8001) { System.Threading.Thread.Sleep((int)m.WParam); return; }
        base.WndProc(ref m);
    }

    void Everything()
    {
        Text = "测试窗口"; ClientSize = new Size(760, 560);
        MainMenuStrip = new MenuStrip();
        foreach (string s in new[] { "文件", "编辑" })
        {
            ToolStripMenuItem top = new ToolStripMenuItem(s), item = new ToolStripMenuItem(s + "里的第一项");
            item.Click += delegate { Log("click", item.Text, ""); };
            top.DropDownItems.Add(item); MainMenuStrip.Items.Add(top);
        }
        Controls.Add(MainMenuStrip);
        Put(new TextBox(), "标题", 100, 40, 300, 28);
        TextBox body = Put(new TextBox(), "正文", 100, 80, 420, 180);
        body.Multiline = true; body.AcceptsReturn = true; body.AcceptsTab = true; body.MaxLength = 0; body.ScrollBars = ScrollBars.Vertical;
        TextBox secret = Put(new TextBox(), "密码", 100, 280, 200, 28); secret.UseSystemPasswordChar = true;
        CheckBox open = Put(new CheckBox(), "公开", 100, 320, 80, 26);
        open.CheckedChanged += delegate { Log("checked", "公开", open.Checked.ToString()); };
        Label state = Put(new Label(), "状态", 100, 350, 400, 26); state.Text = "没有保存";
        Put(new Button(), "保存", 100, 390, 90, 32).Click += delegate { state.Text = "已保存"; };
        Put(new Button(), "半秒后", 200, 390, 90, 32).Click += delegate { After(500, delegate { state.Text = "半秒到了"; state.BackColor = Color.Gold; Log("shown", "半秒后", ""); }); };
        Put(new Button(), "三秒后", 300, 390, 90, 32).Click += delegate { After(3000, delegate { state.Text = "三秒到了"; state.BackColor = Color.LightBlue; Log("shown", "三秒后", ""); }); };
        Put(new Button(), "没反应", 400, 390, 90, 32);
        Put(new Button(), "弹窗", 500, 390, 90, 32).Click += delegate { BeginInvoke(new Action(delegate { MessageBox.Show(this, "真的要继续吗？", "请确认", MessageBoxButtons.OKCancel); Log("closed", "请确认", ""); })); };
        Put(new Button(), "发送", 600, 390, 90, 32);
        ListBox list = Put(new ListBox(), "列表", 560, 40, 160, 140);
        for (int i = 1; i <= 30; i++) list.Items.Add("第 " + i + " 项");
        list.SelectedIndexChanged += delegate { Log("selected", "列表", "" + list.SelectedItem); };
        Panel video = Put(new Panel(), "视频", 560, 200, 160, 120);
        if (Environment.GetEnvironmentVariable("TESTFORM_VIDEO") == "1")
        {
            Random r = new Random(1); Timer t = new Timer(); t.Interval = 30;
            t.Tick += delegate { video.BackColor = Color.FromArgb(r.Next(256), r.Next(256), r.Next(256)); };
            t.Start();
        }
    }

    void Grid()
    {
        Text = "很多按钮"; ClientSize = new Size(960, 660);
        Random r = new Random(7);
        for (int i = 0; i < 200; i++)
        {
            int cx = i % 20 * 48 + 2, cy = i / 20 * 65 + 6, w = r.Next(16, 45), h = r.Next(16, 40);
            string name = i % 10 == 9 ? "更多" : "钮" + i;
            Button b = Put(new Button(), name, cx + r.Next(0, 46 - w), cy, w, h);
            string id = "" + i; b.Click += delegate { Log("hit", id, ""); };
            b.Font = new Font("Microsoft YaHei UI", 7f);
        }
    }

    // Text that is only painted: no control tree, like many games and remote desktops.
    string[] painted = { "Export", "Print", "Search", "Delete", "Settings", "Refresh" };
    void Painted()
    {
        Text = "只有画面"; ClientSize = new Size(700, 420); BackColor = Color.White;
        Paint += delegate(object s, PaintEventArgs e)
        {
            for (int i = 0; i < painted.Length; i++)
            {
                Rectangle b = Box(i);
                e.Graphics.FillRectangle(Brushes.Gainsboro, b);
                e.Graphics.DrawString(painted[i], new Font("Segoe UI", 13f), Brushes.Black, b.X + 14, b.Y + 10);
            }
        };
        MouseDown += delegate(object s, MouseEventArgs e)
        {
            for (int i = 0; i < painted.Length; i++) if (Box(i).Contains(e.Location)) { Log("click", painted[i], ""); return; }
            Log("click", "(nothing)", e.X + "," + e.Y);
        };
    }
    static Rectangle Box(int i) { return new Rectangle(30 + i % 3 * 220, 60 + i / 3 * 150, 160, 48); }

    // Jumps to the front again and again, like a chat window, and says what was typed into it.
    void Thief()
    {
        Text = "抢焦点的窗口"; ClientSize = new Size(300, 120); TopMost = true;
        TextBox t = Put(new TextBox(), "聊天", 10, 10, 280, 60); t.Multiline = true; t.AcceptsReturn = true;
        Unlock();
        Random r = new Random(Environment.TickCount);
        IntPtr before = IntPtr.Zero;
        Action steal = null, back = null;
        steal = delegate { before = GetForegroundWindow(); SetForegroundWindow(Handle); t.Focus(); Log("steal", "", GetForegroundWindow() == Handle ? "ok" : "no"); After(r.Next(60, 200), back); };
        back = delegate { if (before != IntPtr.Zero && before != Handle) SetForegroundWindow(before); After(r.Next(30, 400), steal); };
        Shown += delegate { After(300, steal); };
    }

    [STAThread]
    public static void Main(string[] a)
    {
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) { }
        path = a[1];
        Application.EnableVisualStyles();
        TestForm f = new TestForm();
        f.StartPosition = FormStartPosition.Manual; f.Location = new Point(int.Parse(a[2]), int.Parse(a[3])); f.AutoScaleMode = AutoScaleMode.None;
        f.Font = new Font("Microsoft YaHei UI", 9f);
        if (a[0] == "grid") f.Grid(); else if (a[0] == "painted") f.Painted(); else if (a[0] == "thief") f.Thief(); else f.Everything();
        f.Shown += delegate { Unlock(); f.Activate(); Log("ready", f.Text, f.Handle.ToString()); };
        Application.Run(f);
    }
}
