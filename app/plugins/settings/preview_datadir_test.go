package settings

import (
	"image"
	"image/png"
	"os"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 设了 HIRO_PREVIEW_OUT 才画：存储空间页「数据目录」一节的几种状态（界面验收用，PNG 不进仓库，设计 2026-12-07 2.2）。
func TestPreviewDataDir(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	shot := func(name, live string, mf *moveFake, prep func(h *plugintest.Host, tt *ui.Tester)) {
		h, tt := moveTester(t, live, mf)
		tt.SetScale(2)
		if prep != nil {
			prep(h, tt)
		}
		tt.Frame()
		tt.Frame()
		a, ok := tt.AccessByRole(ui.RoleButton, "更改数据目录…")
		if !ok {
			t.Fatal("没有更改按钮")
		}
		top := a.Bounds.Y - 200
		img := tt.Image()
		b := img.Bounds()
		r := image.Rect(0, int(top*2), b.Dx(), int((top+620)*2)).Intersect(b)
		sub := img.SubImage(r)
		_ = os.MkdirAll(out, 0o755)
		w, err := os.Create(filepath.Join(out, name+".png"))
		if err != nil {
			t.Fatal(err)
		}
		defer w.Close()
		_ = png.Encode(w, sub)
	}
	shot("datadir-idle", "", &moveFake{}, nil)
	shot("datadir-job-running", "20261207-1", &moveFake{}, nil)
	shot("datadir-confirm", "", &moveFake{picked: `D:\Games\初星助手数据`}, func(_ *plugintest.Host, tt *ui.Tester) {
		_ = plugintest.ClickButton(tt, "更改数据目录…")
		tt.Frame()
		tt.Frame()
	})
}
