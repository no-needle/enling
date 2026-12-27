// 恩零当前用户安装向导。先解压到独立目录并通过离线自检，再切换程序目录。
// System 提供异常和路径比较，IO 与 Compression 读取内嵌的 ZIP 资源。
using System;
using System.IO;
using System.IO.Compression;
// Reflection 只读取本安装器的资源，Diagnostics 启动随包解释器。
using System.Reflection;
using System.Diagnostics;
// Drawing 与 Windows Forms 绘制安装向导，Tasks 避免解压时阻塞窗口。
using System.Drawing;
using System.Windows.Forms;
using System.Threading.Tasks;

[assembly: AssemblyTitle("恩零桌面执行器安装向导")]
[assembly: AssemblyProduct("恩零桌面执行器")]
[assembly: AssemblyVersion("1.1.0.0")]

internal static class EnlingSetup {
    static readonly string Home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Enling", "Executor");

    static void Extract(string dir) {
        string prefix = Path.GetFullPath(dir) + Path.DirectorySeparatorChar;
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload"))
        using (var zip = new ZipArchive(stream, ZipArchiveMode.Read)) {
            foreach (var entry in zip.Entries) {
                string path = Path.GetFullPath(Path.Combine(dir, entry.FullName));
                if (!path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using (var input = entry.Open())
                using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                    input.CopyTo(output);
            }
        }
    }

    static void Check(string dir) {
        // -I 忽略系统 Python 配置；只允许包内解释器和 Windows 系统 DLL 参与验证。
        var info = new ProcessStartInfo(Path.Combine(dir, @"runtime\python.exe"), "-I -B verify_install.py");
        info.WorkingDirectory = dir;
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.RedirectStandardError = true;
        info.EnvironmentVariables["TEMP"] = dir;
        info.EnvironmentVariables["TMP"] = dir;
        info.EnvironmentVariables["PATH"] = Environment.SystemDirectory;
        foreach (string key in new[]{"PYTHONPATH","PYTHONHOME","TCL_LIBRARY","TK_LIBRARY","VIRTUAL_ENV"})
            info.EnvironmentVariables.Remove(key);
        using (var process = Process.Start(info)) {
            if (!process.WaitForExit(90000)) {
                process.Kill();
                throw new TimeoutException("运行环境验证超时。");
            }
            if (process.ExitCode != 0) throw new InvalidDataException("运行环境验证失败。"+process.StandardError.ReadToEnd());
        }
    }

    static void Install(string target) {
        // 只清理本次新建的临时目录，不删除已有安装。旧版本目录留作回退。
        string temp = target + ".stage-" + Guid.NewGuid().ToString("N");
        Directory.CreateDirectory(temp);
        try {
            Extract(temp);
            Check(temp);
            if (Directory.Exists(target)) {
                if (!File.Exists(Path.Combine(target,"desktop.install")))
                    throw new IOException("目标目录已有其他文件，请先检查目录。");
                string backup = target + ".previous-" + Guid.NewGuid().ToString("N");
                // Windows 文件锁用来确认旧进程已退出，防止运行中替换执行器。
                using (File.Open(Path.Combine(target,".executor.lock"),FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None)) {}
                Directory.Move(target, backup);
                try {
                    Directory.Move(temp,target);
                    foreach (var item in new[]{".env","installed","active-client.zip"}) {
                        string old = Path.Combine(backup,item), next = Path.Combine(target,item);
                        if (File.Exists(old)) File.Move(old,next);
                        else if (Directory.Exists(old)) Directory.Move(old,next);
                    }
                } catch {
                    if (Directory.Exists(target)) {
                        Directory.Move(target,temp);
                        foreach (var item in new[]{".env","installed","active-client.zip"}) {
                            string old = Path.Combine(temp,item), next = Path.Combine(backup,item);
                            if (File.Exists(old)) File.Move(old,next);
                            else if (Directory.Exists(old)) Directory.Move(old,next);
                        }
                    }
                    Directory.Move(backup,target);
                    throw;
                }
            } else Directory.Move(temp,target);
        } finally {
            if (Directory.Exists(temp) && !Directory.Exists(Path.Combine(temp,"installed")) && !File.Exists(Path.Combine(temp,".env")))
                Directory.Delete(temp,true);
        }
    }

    static void Shortcut(string folder) {
        // 使用 Windows 自带快捷方式接口，路径和参数分开设置以支持中文及空格。
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic link = shell.CreateShortcut(Path.Combine(folder,"恩零桌面执行器.lnk"));
        link.TargetPath = Path.Combine(Home, @"runtime\pythonw.exe");
        link.Arguments = "-Es \"" + Path.Combine(Home,"launch.py") + "\"";
        link.IconLocation = Path.Combine(Home,"enling.ico");
        link.WorkingDirectory = Home;
        link.Save();
    }

    [STAThread]
    static int Main(string[] args) {
        if (args.Length == 1 && args[0] == "/verify") {
            // 在完全独立的短路径中覆盖安装两次，校验用户绑定和插件目录的保留行为。
            string scratch = Path.Combine(Environment.CurrentDirectory, "check-" + Guid.NewGuid().ToString("N").Substring(0,10));
            try {
                string demo = Path.Combine(scratch,"设备 A");
                Install(demo);
                File.WriteAllText(Path.Combine(demo,".env"),"demo");
                Directory.CreateDirectory(Path.Combine(demo,"installed"));
                File.WriteAllText(Path.Combine(demo,"installed","example"),"example");
                Install(demo);
                if (File.ReadAllText(Path.Combine(demo,".env"))!="demo" ||
                    File.ReadAllText(Path.Combine(demo,"installed","example"))!="example") return 2;
                return 0;
            }
            catch (Exception error) { File.WriteAllText("verify-error.txt",error.ToString()); return 1; }
            finally { if (Directory.Exists(scratch)) Directory.Delete(scratch,true); }
        }
        Application.EnableVisualStyles();
        var blue = Color.FromArgb(49,91,255);
        var form = new Form {Text="恩零桌面执行器", ClientSize=new Size(550,330), BackColor=Color.White,
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath), StartPosition=FormStartPosition.CenterScreen,
            Font=new Font("Microsoft YaHei UI",10), FormBorderStyle=FormBorderStyle.FixedDialog, MaximizeBox=false};
        var title = new Label {Text="N⁰   恩零", Font=new Font("Microsoft YaHei UI",17,FontStyle.Bold), ForeColor=blue, AutoSize=true, Location=new Point(30,24)};
        var heading = new Label {Text="安装桌面执行器", Font=new Font("Microsoft YaHei UI",18,FontStyle.Bold), ForeColor=Color.FromArgb(16,24,40), AutoSize=true, Location=new Point(30,82)};
        var detail = new Label {Text="已包含运行环境，仅安装到当前用户目录。\r\n"+Home, ForeColor=Color.FromArgb(83,98,122), Bounds=new Rectangle(32,138,488,60)};
        var desktop = new CheckBox {Text="创建桌面快捷方式", Checked=true, AutoSize=true, Location=new Point(34,202)};
        var action = new Button {Text="开始安装", BackColor=blue, ForeColor=Color.White, FlatStyle=FlatStyle.Flat, Bounds=new Rectangle(355,257,160,44)};
        var progress = new ProgressBar {Bounds=new Rectangle(34,215,480,6), Style=ProgressBarStyle.Marquee, Visible=false};
        form.Controls.AddRange(new Control[]{title,heading,detail,desktop,action,progress});
        bool busy=false, complete=false;
        form.FormClosing += (s,e)=>{ e.Cancel=busy; };
        action.Click += async (s,e)=>{
            if (complete) {
                Process.Start(new ProcessStartInfo(Path.Combine(Home,@"runtime\pythonw.exe"),"-Es \""+Path.Combine(Home,"launch.py")+"\""){WorkingDirectory=Home});
                form.Close();
                return;
            }
            busy=true; action.Enabled=false; desktop.Visible=false; progress.Visible=true;
            heading.Text="正在安装"; detail.Text="正在解压并验证运行环境，请稍候。";
            try {
                await Task.Run(()=>Install(Home));
                complete=true;
                heading.Text="安装完成"; action.Text="打开执行器"; detail.Text="打开执行器，按提示绑定企业设备。";
                Shortcut(Environment.GetFolderPath(Environment.SpecialFolder.Programs));
                if (desktop.Checked) Shortcut(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory));
            } catch (Exception ex) {
                if (complete) detail.Text="已安装，快捷方式创建失败。请从安装目录启动。";
                else { heading.Text="未完成安装"; detail.Text="请先退出运行中的执行器，然后重试。\r\n"+ex.Message; action.Text="重试"; }
            } finally {
                busy=false; action.Enabled=true; progress.Visible=false; desktop.Visible=!complete;
            }
        };
        Application.Run(form);
        return 0;
    }
}
