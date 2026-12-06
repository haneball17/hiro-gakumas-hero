package shell

import (
	"image/png"
	"os"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"
)

// 设了 HIRO_PREVIEW_OUT 才画：输入框左下角「通用助手」快速开关，开 / 关两张（界面验收用，PNG 不进仓库）
func TestPreviewAssistantToggle(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	a, _ := newTestApp(newMem(), &fakeCall{}, nil, viewReg())
	on := true
	a.d.AssistantOn = func() bool { return on }
	a.d.SetAssistant = func(v bool) error { on = v; return nil }
	a.d.Permission = func() string { return PermRead }
	tt := ui.NewTester(a.View, 1280, 800)
	tt.SetScale(2)
	tt.Frame()
	save := func(name string) {
		_ = os.MkdirAll(out, 0o755)
		w, err := os.Create(filepath.Join(out, name+".png"))
		if err != nil {
			t.Fatal(err)
		}
		defer w.Close()
		_ = png.Encode(w, tt.Image())
	}
	save("composer-assistant-on")
	_ = tt.Click("通用助手：开")
	tt.Frame()
	tt.Frame()
	save("composer-assistant-off")
}
