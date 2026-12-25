package extplugin

import (
	"path/filepath"
	"runtime"
	"testing"
)

// examples/advisor-plugin 的清单过桌面端校验（「从文件夹安装」能装）；command 里的 ${HIRO_PYTHON} 展开成 hiro 自己的 Python。
func TestExampleAdvisorManifest(t *testing.T) {
	m, err := LoadManifest(filepath.Join("..", "..", "examples", "advisor-plugin"))
	if err != nil {
		t.Fatal(err)
	}
	if len(DecisionPoints(m)) == 0 || m.Category != "exam" {
		t.Fatalf("示例插件要声明接管：%+v", m.Contributes.Advisors)
	}
	argv := expandCommand(m.Command, "/h")
	want := filepath.Join("/h", "src", ".venv", "bin", "python")
	if runtime.GOOS == "windows" {
		want = filepath.Join("/h", "src", ".venv", "Scripts", "python.exe")
	}
	if argv[0] != want || argv[1] != "advisor.py" {
		t.Fatalf("展开不对：%v", argv)
	}
}
