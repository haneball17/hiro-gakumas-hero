package shell

import (
	"fmt"
	"image/png"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// 设了 HIRO_PREVIEW_OUT 才画：页面开的任务出错后，首页出错卡上多了「看 AI 分析」（终审 2 I1，界面验收用，PNG 不进仓库）
func TestPreviewHomeFailedAnalysis(t *testing.T) {
	out := os.Getenv("HIRO_PREVIEW_OUT")
	if out == "" {
		t.Skip("没设 HIRO_PREVIEW_OUT")
	}
	st := fmt.Sprintf(`{"current":null,"recent":[{"id":"j6","kind":"hajime","state":"failed","summary":"初 · 月村手毬","started_at":%d,"ended_at":%d,"reason":"SELECT_DRINK：饮料候选都没认出"}]}`, at(time.Hour), at(50*time.Minute))
	f := &homeFx{gameOK: true, status: st}
	a, _, _, tt := f.app(t)
	a.analysisOf = map[string]*Thread{"j6": a.analysisThread("初 · 月村手毬")}
	a.toasts = nil
	tt.SetScale(2)
	tt.Frame()
	tt.Frame()
	_ = os.MkdirAll(out, 0o755)
	w, err := os.Create(filepath.Join(out, "home-failed-analysis.png"))
	if err != nil {
		t.Fatal(err)
	}
	defer w.Close()
	_ = png.Encode(w, tt.Image())
}
