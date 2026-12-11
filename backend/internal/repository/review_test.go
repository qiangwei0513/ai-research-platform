package repository

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"os"
	"sync"
	"testing"
	"time"

	"github.com/qiangwei0513/ai-research-platform/backend/internal/model"
)

func planForTest(query string) *model.SearchPlan {
	return &model.SearchPlan{Goal: "调查校园通勤", Searches: []model.SearchItem{{Query: query, Reason: "对比耗时"}, {Query: "路线变更", Reason: "核对通知"}}}
}

// Set REVIEW_TEST_MYSQL_DSN to a dedicated disposable database. Creates fresh
// synthetic users and tasks, never deletes or truncates unrelated records.
func TestPlanReviewMySQL(t *testing.T) {
	dsn := os.Getenv("REVIEW_TEST_MYSQL_DSN")
	if dsn == "" {
		t.Skip("requires a disposable MySQL database")
	}
	ctx := context.Background()
	s, err := Open(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer s.DB.Close()
	if err = s.Migrate(ctx); err != nil {
		t.Fatal(err)
	}
	createUser := func() string {
		u, e := s.CreateUser(ctx, NewID()+"@test.invalid", "disabled")
		if e != nil {
			t.Fatal(e)
		}
		return u.ID
	}
	owner, other := createUser(), createUser()
	start := func(t *testing.T) (Job, model.Task) {
		t.Helper()
		task, created, e := s.CreateAsyncTask(ctx, owner, "测试人工确认", "research", true, NewID(), 10, TaskOptions{ReviewPlan: true})
		if e != nil || !created {
			t.Fatal("create", e)
		}
		j, claimed, e := s.ClaimJob(ctx, task.ID, time.Minute)
		if e != nil || !claimed || j.Phase != "plan" {
			t.Fatal("claim plan", j, e)
		}
		run := model.AgentRun{Stage: "planner", Status: "succeeded", StartedAt: time.Now().UTC(), FinishedAt: time.Now().UTC()}
		state, e := s.CompleteJob(ctx, task.ID, j.Token, Completion{Plan: planForTest("原词"), Runs: []model.AgentRun{run}, Messages: []json.RawMessage{json.RawMessage(`{"kind":"review_requested"}`)}}, time.Second)
		if e != nil || state.Status != model.AwaitingReview || !state.ReviewPlan {
			t.Fatal("pause", state, e)
		}
		return j, state
	}
	t.Run("pause edit resume trace", func(t *testing.T) {
		j, paused := start(t)
		id := paused.ID
		plan := planForTest("新词")
		if _, ok, e := s.ClaimJob(ctx, id, time.Minute); e != nil || ok {
			t.Fatal("claimed pending review", e)
		}
		if owned, e := s.RenewJob(ctx, id, j.Token, time.Minute); e != nil || owned {
			t.Fatal("old lease active", e)
		}
		if _, e := s.PlanReview(ctx, other, id); !errors.Is(e, sql.ErrNoRows) {
			t.Fatal("foreign read", e)
		}
		if _, e := s.ApprovePlan(ctx, other, id, paused.Version, planForTest("新词")); !errors.Is(e, sql.ErrNoRows) {
			t.Fatal("foreign approval", e)
		}
		fresh, e := s.PlanReview(ctx, owner, id)
		if e != nil || fresh.Version != paused.Version || fresh.Original.Searches[0].Query != "原词" {
			t.Fatal(fresh, e)
		}
		if _, e = s.ApprovePlan(ctx, owner, id, paused.Version-1, plan); !errors.Is(e, ErrConflict) {
			t.Fatal("stale edit", e)
		}
		var wg sync.WaitGroup
		errs := make(chan error, 2)
		for i := 0; i < 2; i++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				_, e := s.ApprovePlan(ctx, owner, id, paused.Version, planForTest("新词"))
				errs <- e
			}()
		}
		wg.Wait()
		close(errs)
		for e := range errs {
			if e != nil {
				t.Fatal(e)
			}
		}
		if _, e := s.ApprovePlan(ctx, owner, id, paused.Version, planForTest("竞态提交")); !errors.Is(e, ErrConflict) {
			t.Fatal("conflicting edit", e)
		}
		var pending int
		if e := s.DB.QueryRowContext(ctx, "SELECT COUNT(*) FROM task_outbox WHERE task_id=?", id).Scan(&pending); e != nil || pending != 1 {
			t.Fatal("duplicate queue entries", e, pending)
		}
		j, claimed, e := s.ClaimJob(ctx, id, time.Minute)
		if e != nil || !claimed || j.Phase != "resume" || j.Plan.Searches[0].Query != "新词" || j.MaxAttempts != 4 {
			t.Fatal("resume", j, e)
		}
		if j.Task.DeadlineAt.After(time.Now().Add(31 * time.Minute)) {
			t.Fatal("resume should have separate execution budget")
		}
		if _, claimed, e = s.ClaimJob(ctx, id, time.Minute); e != nil || claimed {
			t.Fatal("duplicate resume", e)
		}
		r := model.AgentRun{Stage: "writer", Status: "succeeded", StartedAt: time.Now().UTC(), FinishedAt: time.Now().UTC()}
		completed, e := s.CompleteJob(ctx, id, j.Token, Completion{Report: &model.Report{Result: "报告", Messages: []json.RawMessage{json.RawMessage(`{"kind":"report_ready"}`)}}, Runs: []model.AgentRun{r}}, time.Second)
		if e != nil || completed.Status != "succeeded" {
			t.Fatal(completed, e)
		}
		report, e := s.Report(ctx, owner, id)
		if e != nil || len(report.Messages) != 2 {
			t.Fatal("trace", report, e)
		}
		runs, e := s.Runs(ctx, owner, id)
		if e != nil || len(runs) != 2 || runs[0].Stage != "planner" {
			t.Fatal("runs", runs, e)
		}
		record, e := s.PlanReview(ctx, owner, id)
		if e != nil || record.Decision != "edited" || record.DecidedAt == nil || record.Reviewer != owner || record.Approved.Searches[0].Query != "新词" || record.Original.Searches[0].Query != "原词" {
			t.Fatal("audit trail", record, e)
		}
	})
	t.Run("cancel stops continuation", func(t *testing.T) {
		_, p := start(t)
		if _, e := s.CancelJob(ctx, owner, p.ID); e != nil {
			t.Fatal(e)
		}
		if _, e := s.ApprovePlan(ctx, owner, p.ID, p.Version, planForTest("原词")); !errors.Is(e, ErrConflict) {
			t.Fatal("resurrected cancellation", e)
		}
		a, e := s.PlanReview(ctx, owner, p.ID)
		if e != nil || a.Decision != "cancelled" {
			t.Fatal(a, e)
		}
	})
	t.Run("approval expiration", func(t *testing.T) {
		_, p := start(t)
		_, e := s.DB.ExecContext(ctx, "UPDATE tasks SET deadline_at=UTC_TIMESTAMP()-INTERVAL 1 SECOND WHERE id=?", p.ID)
		if e != nil {
			t.Fatal(e)
		}
		if _, e = s.ApprovePlan(ctx, owner, p.ID, p.Version, planForTest("原词")); !errors.Is(e, ErrConflict) {
			t.Fatal("late approval", e)
		}
		state, recovered, e := s.RecoverJob(ctx, p.ID, time.Second)
		if e != nil || !recovered || state.ErrorCode != "review_expired" {
			t.Fatal(state, e)
		}
	})
}
