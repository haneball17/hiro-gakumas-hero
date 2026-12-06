package settings

import (
	"image/png"
	"os"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 设了 HIRO_PREVIEW_OUT 才画：设置 → AI 模型里「出错分析附截图」开关，开着 / 关了两张（界面验收用，PNG 不进仓库）
func TestPreviewErrorShots(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	f := &fake{s: Settings{Provider: "deepseek", Model: "deepseek-flash", HasKey: true, WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{})
	tt := ui.NewTester(func(c *ui.Context) { p.Panel(c, h, "model") }, 520, 1500)
	tt.SetScale(2)
	tt.Frame()
	_ = tt.Click("AI 模型")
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
	save("error-shots-on")
	if err := tt.Click(aiShotsLabel); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	save("error-shots-off")
	if !f.s.ErrorShotsToModelOff {
		t.Fatal("点了应存成 error_shots_to_model_off")
	}
}
