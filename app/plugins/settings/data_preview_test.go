package settings

import (
	"image/png"
	"os"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

// 离屏画「游戏数据」一块的几种状态（设了 HIRO_PREVIEW_OUT 才画，PNG 不进仓库）。
func TestPreviewDataBlock(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("设 HIRO_PREVIEW_OUT 才画")
	}
	cases := []struct {
		name, check string
		set         func(s *S, h *plugintest.Host)
	}{
		{"latest", dataLatest, nil},
		{"new", dataNew, nil},
		{"updating", dataNew, func(s *S, _ *plugintest.Host) {
			s.data.updating, s.data.lines = true, []string{"读取最新版本", "要下载 153 张表（约 5.2 MB）", "下载 80/153 张表"}
		}},
		{"job", dataNew, func(_ *S, h *plugintest.Host) { h.Live = "job-1" }},
		{"needs-app", dataNeedsApp, nil},
		{"failed", dataNew, func(s *S, _ *plugintest.Host) {
			s.data.failed = "t.IdolCard.jsonl.gz：内容哈希不对（检查网络后重试）"
		}},
		{"done", dataLatest, func(s *S, _ *plugintest.Host) { s.data.done = "已更新到 edc305a" }},
	}
	for _, tc := range cases {
		f := &fake{secrets: map[string]string{}, ready: true}
		f.s = Settings{Provider: "deepseek", WizardDone: true}
		h := plugintest.New(map[string]string{"doctor": `{"items":[]}`, "data check": tc.check})
		s := New(f.deps())
		p := s.Plugin()
		tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "env") }), 560, 520)
		tt.Frame()
		tt.Frame()
		if tc.set != nil {
			tc.set(s, h)
		}
		tt.Frame()
		fp, err := os.Create(filepath.Join(out, "data-"+tc.name+".png"))
		if err != nil {
			t.Fatal(err)
		}
		if err := png.Encode(fp, tt.Image()); err != nil {
			t.Fatal(err)
		}
		_ = fp.Close()
	}
}
