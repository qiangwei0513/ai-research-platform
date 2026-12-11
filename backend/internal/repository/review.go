package repository

import (
	"context"
	"database/sql"
	"encoding/json"
	"reflect"
	"time"

	"github.com/qiangwei0513/ai-research-platform/backend/internal/model"
)

const reviewWindow = 24 * time.Hour
const executionWindow = 30 * time.Minute

// Returning the plan releases the lease and completes the planning attempt.
// A waiting task has no queue entry. Approval alone creates its continuation.
func pauseForReview(ctx context.Context, tx *sql.Tx, j Job, r Completion, now time.Time) (model.Task, error) {
	t := j.Task
	if err := r.Plan.Normalize(); err != nil {
		return t, err
	}
	raw, err := json.Marshal(r.Plan)
	if err != nil {
		return t, err
	}
	trace, err := json.Marshal(r.Messages)
	if err != nil {
		return t, err
	}
	runs, err := json.Marshal(r.Runs)
	if err != nil {
		return t, err
	}
	t.Status = model.AwaitingReview
	t.Version++
	t.DeadlineAt = now.Add(reviewWindow)
	if _, err = tx.ExecContext(ctx, "UPDATE task_plan_reviews SET original=?,planner_runs=?,planner_messages=?,version=? WHERE task_id=?", string(raw), string(runs), string(trace), t.Version, t.ID); err != nil {
		return t, err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE tasks SET status=?,version=?,deadline_at=? WHERE id=?", t.Status, t.Version, t.DeadlineAt, t.ID); err != nil {
		return t, err
	}
	if _, err = tx.ExecContext(ctx, "UPDATE task_jobs SET lease_token='',lease_until=NULL WHERE task_id=?", t.ID); err != nil {
		return t, err
	}
	j.Task = t
	return j.View(), appendEventLocked(ctx, tx, j.View(), nil)
}
func scanReview(row scanner) (model.PlanReview, error) {
	var r model.PlanReview
	var proposed, approved, trace []byte
	err := row.Scan(&r.Status, &r.Version, &proposed, &approved, &r.Decision, &r.Reviewer, &r.DecidedAt, &trace)
	if err != nil {
		return r, err
	}
	if proposed != nil {
		if err = json.Unmarshal(proposed, &r.Original); err != nil {
			return r, err
		}
	}
	if approved != nil {
		if err = json.Unmarshal(approved, &r.Approved); err != nil {
			return r, err
		}
	}
	if trace != nil {
		err = json.Unmarshal(trace, &r.Messages)
	}
	return r, err
}

const reviewSelect = "SELECT t.status,r.version,r.original,r.approved,r.decision,COALESCE(r.reviewer,''),r.decided_at,r.planner_messages FROM task_plan_reviews r JOIN tasks t ON t.id=r.task_id WHERE t.user_id=? AND t.id=?"

func (s *Store) PlanReview(ctx context.Context, user, id string) (model.PlanReview, error) {
	return scanReview(s.DB.QueryRowContext(ctx, reviewSelect, user, id))
}

// Task lock serializes cancel, lease recovery and competing edits. Identical
// retries return current state and never enqueue a second continuation.
func (s *Store) ApprovePlan(ctx context.Context, user, id string, version int64, plan *model.SearchPlan) (model.Task, error) {
	if err := plan.Normalize(); err != nil {
		return model.Task{}, err
	}
	tx, err := s.DB.BeginTx(ctx, nil)
	if err != nil {
		return model.Task{}, err
	}
	defer tx.Rollback()
	j, err := lockJob(ctx, tx, id)
	if err != nil {
		return model.Task{}, err
	}
	if j.Task.UserID != user {
		return model.Task{}, sql.ErrNoRows
	}
	r, err := scanReview(tx.QueryRowContext(ctx, reviewSelect, user, id))
	if err != nil {
		return model.Task{}, err
	}
	if r.Version != version || r.Original == nil {
		return j.View(), ErrConflict
	}
	if r.Approved != nil {
		if reflect.DeepEqual(r.Approved, plan) {
			return j.View(), nil
		}
		return j.View(), ErrConflict
	}
	now, err := databaseNow(ctx, tx)
	if err != nil {
		return j.Task, err
	}
	if j.Task.Status != model.AwaitingReview || !j.Task.DeadlineAt.After(now) {
		return j.View(), ErrConflict
	}
	raw, err := json.Marshal(plan)
	if err != nil {
		return j.Task, err
	}
	decision := "approved"
	if !reflect.DeepEqual(r.Original, plan) {
		decision = "edited"
	}
	if _, err = tx.ExecContext(ctx, "UPDATE task_plan_reviews SET approved=?,decision=?,reviewer=?,decided_at=? WHERE task_id=?", string(raw), decision, user, now, id); err != nil {
		return j.Task, err
	}
	j.Task.Status = "queued"
	j.Task.Version++
	j.Task.DeadlineAt = now.Add(executionWindow)
	if _, err = tx.ExecContext(ctx, "UPDATE tasks SET status='queued',version=?,deadline_at=? WHERE id=?", j.Task.Version, j.Task.DeadlineAt, id); err != nil {
		return j.Task, err
	}
	// The extra successful planning attempt must not consume the retry allowance.
	j.MaxAttempts++
	j.AvailableAt = now
	j.StartedAt = nil
	if _, err = tx.ExecContext(ctx, "UPDATE task_jobs SET max_attempts=?,available_at=?,attempt_started_at=NULL WHERE task_id=?", j.MaxAttempts, now, id); err != nil {
		return j.Task, err
	}
	if err = enqueueOutbox(ctx, tx, id, now); err != nil {
		return j.Task, err
	}
	if err = appendEventLocked(ctx, tx, j.View(), nil); err != nil {
		return j.Task, err
	}
	return j.View(), tx.Commit()
}
