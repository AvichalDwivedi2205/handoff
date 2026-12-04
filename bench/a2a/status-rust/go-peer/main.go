package main

import (
	"context"
	"crypto/subtle"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"iter"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"time"

	"github.com/a2aproject/a2a-go/v2/a2a"
	"github.com/a2aproject/a2a-go/v2/a2asrv"
	"github.com/a2aproject/a2a-go/v2/a2asrv/taskstore"
	sqlite3 "github.com/mattn/go-sqlite3"
)

// The benchmark has a single authenticated caller and also seeds another owner's task.
type principalKey struct{}

type sqliteStore struct {
	read *sql.Stmt
}

func (s sqliteStore) Get(ctx context.Context, id a2a.TaskID) (*taskstore.StoredTask, error) {
	owner, ok := ctx.Value(principalKey{}).(string)
	if !ok {
		return nil, a2a.ErrTaskNotFound
	}
	var body []byte
	err := s.read.QueryRowContext(ctx, owner, id).Scan(&body)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, a2a.ErrTaskNotFound
	}
	if err != nil {
		return nil, err
	}
	var task a2a.Task
	if err := json.Unmarshal(body, &task); err != nil {
		return nil, err
	}
	return &taskstore.StoredTask{Task: &task, User: owner}, nil
}

func (sqliteStore) Create(context.Context, *a2a.Task) (taskstore.TaskVersion, error) {
	return 0, a2a.ErrUnsupportedOperation
}

func (sqliteStore) Update(context.Context, *taskstore.UpdateRequest) (taskstore.TaskVersion, error) {
	return 0, a2a.ErrUnsupportedOperation
}

func (sqliteStore) List(context.Context, *a2a.ListTasksRequest) (*a2a.ListTasksResponse, error) {
	return nil, a2a.ErrUnsupportedOperation
}

func seed(db *sql.DB) error {
	var rows []struct {
		Owner string          `json:"owner"`
		Task  json.RawMessage `json:"task"`
	}
	if err := json.NewDecoder(os.Stdin).Decode(&rows); err != nil {
		return err
	}
	tx, err := db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if _, err := tx.Exec(`CREATE TABLE tasks (owner TEXT NOT NULL, id TEXT NOT NULL, body BLOB NOT NULL, PRIMARY KEY (owner,id)) WITHOUT ROWID`); err != nil {
		return err
	}
	for _, row := range rows {
		var task a2a.Task
		if err := json.Unmarshal(row.Task, &task); err != nil {
			return err
		}
		if task.ID == "" || (row.Owner != "owner" && row.Owner != "other") {
			return errors.New("invalid task ID or owner in fixture")
		}
		body, err := json.Marshal(&task)
		if err != nil {
			return err
		}
		if _, err := tx.Exec(`INSERT INTO tasks (owner,id,body) VALUES (?,?,?)`, row.Owner, task.ID, body); err != nil {
			return err
		}
	}
	return tx.Commit()
}

func serve(db *sql.DB) error {
	token := os.Getenv("STATUS_BEARER")
	if token == "" {
		return errors.New("set STATUS_BEARER before starting server")
	}
	db.SetMaxOpenConns(10)
	db.SetMaxIdleConns(10)
	stmt, err := db.Prepare(`SELECT body FROM tasks WHERE owner=? AND id=?`)
	if err != nil {
		return err
	}
	defer stmt.Close()
	store := sqliteStore{read: stmt}
	executor := a2asrv.AgentExecutorFunc(func(context.Context, *a2asrv.ExecutorContext) iter.Seq2[a2a.Event, error] {
		return func(yield func(a2a.Event, error) bool) { yield(nil, a2a.ErrUnsupportedOperation) }
	})
	handler := a2asrv.NewJSONRPCHandler(a2asrv.NewHandler(executor, a2asrv.WithTaskStore(store)))
	want := []byte("Bearer " + token)
	mux := http.NewServeMux()
	mux.HandleFunc("POST /a2a", func(w http.ResponseWriter, r *http.Request) {
		if subtle.ConstantTimeCompare([]byte(r.Header.Get("Authorization")), want) != 1 {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		handler.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), principalKey{}, "owner")))
	})
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	defer listener.Close()
	fmt.Println(listener.Addr().(*net.TCPAddr).Port)
	server := &http.Server{Handler: mux, ReadHeaderTimeout: 5 * time.Second}
	return server.Serve(listener)
}

func run() error {
	if len(os.Args) == 2 && os.Args[1] == "version" {
		version, _, source := sqlite3.Version()
		fmt.Printf("SQLite %s %s\n", version, source)
		return nil
	}
	if len(os.Args) != 3 || (os.Args[1] != "sdk" && os.Args[1] != "seed") {
		return errors.New("usage: go-peer {seed|sdk} DB | version")
	}
	path, err := filepath.Abs(os.Args[2])
	if err != nil {
		return err
	}
	dsn := url.URL{Scheme: "file", Path: path}
	if os.Args[1] == "sdk" {
		dsn.RawQuery = "mode=ro"
	}
	db, err := sql.Open("sqlite3", dsn.String())
	if err != nil {
		return err
	}
	defer db.Close()
	if os.Args[1] == "seed" {
		return seed(db)
	}
	return serve(db)
}

func main() {
	if err := run(); err != nil {
		log.Fatal(err)
	}
}
