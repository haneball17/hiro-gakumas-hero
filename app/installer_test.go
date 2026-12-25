package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// 卸载时问要不要保留数据（设计稿 2026-12-07-data-dir-setting-design.md 2.3）：mygo 的卸载最后 RMDir /r "$INSTDIR"，
// 数据目录缺省在安装目录下的 data，不先挪出来就会一起删掉。

func TestInstallerAsksToKeepData(t *testing.T) {
	raw, err := os.ReadFile("installer.nsh")
	if err != nil {
		t.Fatal(err)
	}
	s := string(raw)
	for _, want := range []string{
		"!macro customUnInstall",
		`IfFileExists "$INSTDIR\data\*.*"`,
		"/SD IDYES",                // 静默卸载（/S）缺省保留
		`StrCpy $R0 "$INSTDIR-数据"`, // 挪到安装目录旁边
		`Rename "$INSTDIR\data" "$R0"`,
		`$APPDATA\hiro-console\location.json`, // 指向文件：重装后接着用
		"FileWriteUTF16LE /BOM",
		"Abort",                                // 挪不出来就不卸载，数据不能跟着 RMDir 走
		`IfFileExists "$INSTDIR\data\已搬走.txt"`, // 搬家留下的旧副本：保留也不改指向文件（终审 Important 3）
		"hiro_ask_old:",                        // 旧副本换一句问法：正在用的数据在别处、卸载不动它（CodeRabbit #500）
		"正在用的数据在别的文件夹，卸载不会动它",
	} {
		if !strings.Contains(s, want) {
			t.Errorf("installer.nsh 少了 %q", want)
		}
	}
}

// 用 makensis 真编一遍（本机 / CI 有 makensis 时）：宏和 un. 函数的写法、标签不冲突。
func TestInstallerCompiles(t *testing.T) {
	nsis, err := exec.LookPath("makensis")
	if err != nil {
		t.Skip("没有 makensis")
	}
	dir := t.TempDir()
	inc, _ := filepath.Abs("installer.nsh")
	script := "\xef\xbb\xbfUnicode true\nOutFile \"" + filepath.Join(dir, "t.exe") + "\"\nInstallDir \"$LOCALAPPDATA\\Programs\\初星助手\"\n" +
		"Function CloseApp\n  Pop $0\nFunctionEnd\nFunction un.CloseApp\n  Pop $0\nFunctionEnd\n" +
		"!include \"" + inc + "\"\n" +
		"Section \"main\"\n  WriteUninstaller \"$INSTDIR\\Uninstall.exe\"\nSectionEnd\n" +
		"Section \"Uninstall\"\n  !insertmacro customUnInstall\n  RMDir /r \"$INSTDIR\"\nSectionEnd\n"
	p := filepath.Join(dir, "t.nsi")
	if err := os.WriteFile(p, []byte(script), 0o644); err != nil {
		t.Fatal(err)
	}
	out, err := exec.Command(nsis, "-V2", "-INPUTCHARSET", "UTF8", p).CombinedOutput()
	if err != nil {
		t.Fatalf("makensis 编不过：%v\n%s", err, out)
	}
	if st, err := os.Stat(filepath.Join(dir, "t.exe")); err != nil || st.Size() == 0 {
		t.Fatalf("没生成安装包：%v", err)
	}
}
