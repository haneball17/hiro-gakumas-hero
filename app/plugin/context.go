package plugin

import (
	"context"
	"log"
	"strings"
	"sync"
	"time"
)

// MaxContextRunes 是每个插件那段上下文最多多少字（§7）。
const MaxContextRunes = 1500

// ContextTimeout 是每个插件算上下文最多等多久。
const ContextTimeout = 2 * time.Second

// Gather 并行跑每个插件的 Context，按注册顺序拼成「## 现在的情况」；超时的、空的跳过；都没有时返回 ""。
func Gather(ctx context.Context, r *Registry, h Host, now time.Time, timeout time.Duration) string {
	ps := r.All()
	parts := make([]string, len(ps))
	var wg sync.WaitGroup
	for i, p := range ps {
		if p.Context == nil {
			continue
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			cctx, cancel := context.WithTimeout(ctx, timeout)
			defer cancel()
			done := make(chan string, 1)
			go func() {
				// 一个插件的 Context panic 不带走整个程序（没有 recover 时 goroutine panic = 进程退出）
				defer func() {
					if r := recover(); r != nil {
						log.Printf("插件 %s 的 Context 出错（已跳过）：%v", p.ID, r)
						done <- ""
					}
				}()
				done <- p.Context(cctx, h)
			}()
			select {
			case s := <-done:
				if cctx.Err() == nil {
					parts[i] = truncate(strings.TrimSpace(s), MaxContextRunes)
				}
			case <-cctx.Done():
			}
		}()
	}
	wg.Wait()
	var b strings.Builder
	for i, p := range ps {
		if parts[i] == "" {
			continue
		}
		title := p.ContextTitle
		if title == "" {
			title = p.Name
		}
		b.WriteString("\n### " + title + "\n" + parts[i] + "\n")
	}
	if b.Len() == 0 {
		return ""
	}
	return "## 现在的情况（" + now.Format("01-02 15:04") + "）\n" + strings.TrimLeft(b.String(), "\n")
}

func truncate(s string, n int) string {
	r := []rune(s)
	if len(r) <= n {
		return s
	}
	return string(r[:n])
}

type diagnosisKey struct{}

// WithDiagnosisOnly 标记这一轮是没人在场时的出错自动分析（设计 2026-12-04）：模型只拿查询类工具，
// 不能直接停 / 暂停 / 接管任务、取密码、改编成（终审 2 M3）。要动游戏的照样出确认卡。
func WithDiagnosisOnly(ctx context.Context) context.Context {
	return context.WithValue(ctx, diagnosisKey{}, true)
}

// DiagnosisOnly 是 ctx 带不带 WithDiagnosisOnly 的标记。
func DiagnosisOnly(ctx context.Context) bool {
	v, _ := ctx.Value(diagnosisKey{}).(bool)
	return v
}
