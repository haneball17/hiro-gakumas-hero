package common

import (
	"regexp"
	"strconv"
	"strings"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// collectAllSteps 是一键全收集的步骤顺序（同 hiro.collect_all.STEPS）。
var collectAllSteps = []string{"account", "idols", "supports", "formations", "memories"}

var reCollectStep = regexp.MustCompile(`一键全收集：第 (\d+)/\d+ 步`)

// 按步隔离后（低等级账号设计）一步失败照样往下做：失败的步写「第 N 步（…）运行出错」，保留现场停下的写「第 N 步（…）要保留现场」
var reCollectFailed = regexp.MustCompile(`一键全收集：第 (\d+) 步（[^）]*）(运行出错|要保留现场|中断)`) // 中断：回忆读到一半掉线（N289），重试接着读

// ResumeCollectAll：一键全收集出错后「再试一次」从出错的那一步接着做，前面做完、已入库的几步不再重扫
// （N41，G2 11-26：第 3 步支援卡出错，重试又从首页数值、偶像卡做起，白扫 8 分钟）。读不出第几步时原样返回。
func ResumeCollectAll(params map[string]any, events []plugin.JobEvent) map[string]any {
	at := 0
	redo := map[int]bool{} // 按步隔离后：只重做失败的几步；保留现场停下的那步起都没做
	summary := false       // 跑到了最后的汇总（「一键全收集：完成 N 步…」）：没有就是中途崩了，后面没开始的步骤也要做
	for _, e := range events {
		if m := reCollectStep.FindStringSubmatch(e.Text); m != nil {
			at, _ = strconv.Atoi(m[1])
		}
		// 12-09 起汇总行走 hiro.outcome.result，日志里带「结果：」前缀
		if strings.HasPrefix(strings.TrimPrefix(e.Text, "结果："), "一键全收集：完成 ") {
			summary = true
		}
		if m := reCollectFailed.FindStringSubmatch(e.Text); m != nil {
			n, _ := strconv.Atoi(m[1])
			redo[n] = true
			if m[2] == "要保留现场" {
				for k := n + 1; k <= len(collectAllSteps); k++ {
					redo[k] = true
				}
			}
		}
	}
	if at < 1 || at > len(collectAllSteps) {
		return params
	}
	want := map[string]bool{}
	if only, _ := params["only"].(string); only != "" {
		for _, k := range strings.Split(only, ",") {
			want[strings.TrimSpace(k)] = true
		}
	}
	var left []string
	for i, k := range collectAllSteps {
		pick := i+1 >= at // 旧格式（出错就停）/ 中途崩了：从停下的那步接着做
		if len(redo) > 0 && summary {
			pick = redo[i+1]
		} else if len(redo) > 0 {
			pick = pick || redo[i+1] // 中途崩了：之前失败的几步也带上（#371 CodeRabbit）
		}
		if pick && (len(want) == 0 || want[k]) {
			left = append(left, k)
		}
	}
	if len(left) == 0 {
		return params
	}
	if left[0] != collectAllSteps[0] && (len(want) == 0 || want[collectAllSteps[0]]) {
		// 原来包含「首页数值」的重试总把它带上（多约 1 分钟）：它核对现在登的是哪个号——只重做后面几步时，
		// 玩家中途在游戏里换了号，扫到的就会记到上一个账号名下（#424 CodeRabbit）
		left = append([]string{collectAllSteps[0]}, left...)
	}
	out := map[string]any{}
	for k, v := range params {
		out[k] = v
	}
	out["only"] = strings.Join(left, ",")
	return out
}
