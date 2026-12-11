package agent

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/qiangwei0513/ai-research-platform/backend/internal/model"
	"github.com/qiangwei0513/ai-research-platform/backend/internal/repository"
)

func TestReviewTransport(t *testing.T) {
	p := model.SearchPlan{Goal: "校园", Searches: []model.SearchItem{{Query: "Q1", Reason: "R1"}, {Query: "Q2", Reason: "R2"}}}
	for _, phase := range []string{"plan", "resume"} {
		t.Run(phase, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/research/review" {
					t.Errorf("unexpected route %s", r.URL.Path)
				}
				var req struct {
					Phase string
					Plan  *model.SearchPlan
				}
				if e := json.NewDecoder(r.Body).Decode(&req); e != nil {
					t.Error(e)
				}
				if req.Phase != phase || (phase == "resume" && (req.Plan == nil || req.Plan.Searches[0].Query != "Q1")) || (phase == "plan" && req.Plan != nil) {
					t.Error("unexpected request", req)
				}
				out := map[string]any{"result": "", "mode": "research", "plan": p, "messages": []any{map[string]any{"kind": "handoff"}}}
				if phase == "resume" {
					out["result"] = "研究报告"
				}
				data, _ := json.Marshal(out)
				w.Header().Set("Content-Type", "application/x-ndjson")
				fmt.Fprintf(w, "{\"type\":\"result\",\"data\":%s}\n", data)
			}))
			defer server.Close()
			client := Client{URL: server.URL + "/research"}
			job := repository.Job{Phase: phase, Task: model.Task{ID: "task", Mode: "research", Query: "问题"}}
			if phase == "resume" {
				job.Plan = &p
			}
			c := client.Execute(context.Background(), job)
			if phase == "plan" && (c.Plan == nil || c.Report != nil || len(c.Messages) != 1) {
				t.Fatal(c)
			}
			if phase == "resume" && (c.Report == nil || c.Report.Result == "" || len(c.Report.Messages) != 1) {
				t.Fatal(c)
			}
		})
	}
}

func TestRejectUnapprovedPlanInReport(t *testing.T) {
	approved := model.SearchPlan{Goal: "approved", Searches: []model.SearchItem{{Query: "one", Reason: "first"}, {Query: "two", Reason: "second"}}}
	returned := approved
	returned.Goal = "different"
	raw, _ := json.Marshal(map[string]any{"mode": "research", "result": "report", "plan": returned})
	result := decodeReply(200, raw, repository.Job{Task: model.Task{Mode: "research"}, Phase: "resume", Plan: &approved})
	if result.Report != nil || result.Code != "invalid_result" {
		t.Fatal("unapproved report was accepted", result)
	}
}
