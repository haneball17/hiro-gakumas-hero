package cockpit

import (
	"testing"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// N298（12-09 MuMu）：任务详情还没读到时标题不能叫「对局」（扫描 / 读首页数值也会走到这里）。
func TestTitleFallbackIsTask(t *testing.T) {
	if got := title(nil, "20261209-153448-5268"); got != "任务 20261209-153448-5268" {
		t.Fatalf("title(nil) = %q", got)
	}
	if got := title(&plugin.JobView{}, "x"); got != "任务 x" {
		t.Fatalf("title(no job) = %q", got)
	}
}
