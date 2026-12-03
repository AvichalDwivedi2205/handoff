// The protocol caller uses only the released Go SDK and standard library.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"iter"
	"net/http"
	"os"
	"slices"
	"time"

	"github.com/a2aproject/a2a-go/v2/a2a"
	"github.com/a2aproject/a2a-go/v2/a2aclient"
	"github.com/a2aproject/a2a-go/v2/a2aclient/agentcard"
	"github.com/a2aproject/a2a-go/v2/a2aevent"
)

type observation struct {
	Stage          string   `json:"stage"`
	Task           string   `json:"task,omitempty"`
	QuestionEvents []string `json:"question_events,omitempty"`
	AnswerEvents   []string `json:"answer_events,omitempty"`
	Receipt        string   `json:"receipt,omitempty"`
	TypedError     bool     `json:"typed_terminal_error"`
	Error          string   `json:"error,omitempty"`
}

func observe(events iter.Seq2[a2a.Event, error], root *a2a.Task, kinds *[]string) (*a2a.Task, error) {
	var current *a2a.Task
	for event, err := range events {
		if err != nil {
			return nil, err
		}
		if event.TaskInfo() != root.TaskInfo() {
			return nil, errors.New("stream changed task or context")
		}
		switch event.(type) {
		case *a2a.Task:
			*kinds = append(*kinds, "task")
		case *a2a.TaskArtifactUpdateEvent:
			*kinds = append(*kinds, "artifact")
		case *a2a.TaskStatusUpdateEvent:
			*kinds = append(*kinds, "status")
		default:
			return nil, fmt.Errorf("unexpected event %T", event)
		}
		if current == nil {
			first, ok := event.(*a2a.Task)
			if !ok {
				return nil, errors.New("first event was not a task")
			}
			current = first
		} else {
			current, err = a2aevent.ApplyUpdate(current, event)
			if err != nil {
				return nil, err
			}
		}
	}
	if current == nil {
		return nil, errors.New("empty stream")
	}
	return current, nil
}

func receipt(task *a2a.Task) (string, error) {
	if task.Status.State != a2a.TaskStateCompleted || len(task.Artifacts) != 1 || len(task.Artifacts[0].Parts) != 1 {
		return "", errors.New("expected completed task and one text artifact")
	}
	return task.Artifacts[0].Parts[0].Text(), nil
}

func run(r *observation) error {
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()
	base, tag := os.Getenv("HANDOFF_AGENT_URL"), os.Getenv("FIXTURE_TAG")
	r.Stage = "discovery"
	card, err := agentcard.DefaultResolver.Resolve(ctx, base)
	if err != nil {
		return err
	}
	if len(card.SupportedInterfaces) != 1 || card.SupportedInterfaces[0].URL != base+"/a2a" ||
		card.SupportedInterfaces[0].ProtocolBinding != a2a.TransportProtocolJSONRPC ||
		card.SupportedInterfaces[0].ProtocolVersion != "1.0" || !card.Capabilities.Streaming {
		return errors.New("unexpected discovery interface")
	}
	client, err := a2aclient.NewFromCard(ctx, card, a2aclient.WithJSONRPCTransport(&http.Client{Timeout: 30 * time.Second}))
	if err != nil {
		return err
	}
	ctx = a2aclient.AttachServiceParams(ctx, a2aclient.ServiceParams{"authorization": {"Bearer " + os.Getenv("HANDOFF_A2A_TOKEN")}})
	r.Stage = "initial_send"
	result, err := client.SendMessage(ctx, &a2a.SendMessageRequest{Message: a2a.NewMessage(a2a.MessageRoleUser, a2a.NewTextPart("record-"+tag)),
		Config: &a2a.SendMessageConfig{ReturnImmediately: true}})
	if err != nil {
		return err
	}
	root, ok := result.(*a2a.Task)
	if !ok || root.ID == "" || root.ContextID == "" {
		return errors.New("missing initial task identity")
	}
	r.Task = string(root.ID)
	sub := &a2a.SubscribeToTaskRequest{ID: root.ID}
	r.Stage = "subscribe_question"
	question, err := observe(client.SubscribeToTask(ctx, sub), root, &r.QuestionEvents)
	if err != nil {
		return err
	}
	if question.Status.State != a2a.TaskStateInputRequired || question.Status.Message == nil ||
		len(question.Status.Message.Parts) != 1 || question.Status.Message.Parts[0].Text() != "Choose amber or teal for "+tag+"." {
		return errors.New("wrong receiver question")
	}
	r.Stage = "stream_followup"
	answer, err := observe(client.SendStreamingMessage(ctx, &a2a.SendMessageRequest{
		Message: a2a.NewMessageForTask(a2a.MessageRoleUser, root, a2a.NewTextPart("teal"))}), root, &r.AnswerEvents)
	if err != nil {
		return err
	}
	r.Receipt, err = receipt(answer)
	if err != nil {
		return err
	}
	if !(slices.Equal(r.AnswerEvents, []string{"task"}) || slices.Equal(r.AnswerEvents, []string{"task", "artifact", "status"})) {
		return errors.New("unexpected completed event sequence")
	}
	r.Stage = "get"
	fetched, err := client.GetTask(ctx, &a2a.GetTaskRequest{ID: root.ID})
	if err != nil {
		return err
	}
	value, err := receipt(fetched)
	if err != nil || fetched.TaskInfo() != root.TaskInfo() || value != r.Receipt {
		return errors.New("GetTask disagreed with final stream")
	}
	r.Stage = "subscribe_terminal"
	for _, err := range client.SubscribeToTask(ctx, sub) {
		if !errors.Is(err, a2a.ErrUnsupportedOperation) {
			return fmt.Errorf("unexpected terminal subscribe outcome: %v", err)
		}
		r.TypedError = true
	}
	if !r.TypedError {
		return errors.New("terminal subscription ended without error")
	}
	r.Stage = "complete"
	return nil
}

func main() {
	result := observation{}
	if err := run(&result); err != nil {
		result.Error = err.Error()
	}
	if err := json.NewEncoder(os.Stdout).Encode(result); err != nil {
		os.Exit(1)
	}
}
