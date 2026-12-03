// Command orders accepts customer orders and writes them to PostgreSQL.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
)

const serviceName = "orders"

const placeOrderSQL = `
INSERT INTO orders (client_ref, product_id, quantity) VALUES ($1, $2, $3)
ON CONFLICT (client_ref) DO UPDATE SET client_ref = EXCLUDED.client_ref
RETURNING id, status`

// foreignKeyViolation is the PostgreSQL code for an order naming an unknown product.
const foreignKeyViolation = "23503"

type config struct {
	listen             string
	dbHost             string
	dbPort             string
	dbName             string
	dbUser             string
	dbPassword         string
	poolSize           int32
	lifetimeMin        time.Duration
	lifetimeMax        time.Duration
	statementTimeoutMs int
}

func loadConfig(env func(string) string) (config, error) {
	get := func(name, fallback string) string {
		if value := env(name); value != "" {
			return value
		}
		return fallback
	}
	poolSize, err := strconv.Atoi(get("DB_POOL_SIZE", "2"))
	if err != nil || poolSize < 1 {
		return config{}, fmt.Errorf("DB_POOL_SIZE must be a positive number")
	}
	lifetimeMin, err := strconv.ParseFloat(get("DB_CONN_MAX_LIFETIME_MIN_SECONDS", "60"), 64)
	if err != nil {
		return config{}, fmt.Errorf("DB_CONN_MAX_LIFETIME_MIN_SECONDS: %w", err)
	}
	lifetimeMax, err := strconv.ParseFloat(get("DB_CONN_MAX_LIFETIME_MAX_SECONDS", "90"), 64)
	if err != nil {
		return config{}, fmt.Errorf("DB_CONN_MAX_LIFETIME_MAX_SECONDS: %w", err)
	}
	if lifetimeMax < lifetimeMin {
		return config{}, fmt.Errorf("connection lifetime maximum is below its minimum")
	}
	timeout, err := strconv.Atoi(get("DB_STATEMENT_TIMEOUT_MS", "2000"))
	if err != nil {
		return config{}, fmt.Errorf("DB_STATEMENT_TIMEOUT_MS: %w", err)
	}
	return config{
		listen:             get("LISTEN_ADDRESS", ":8000"),
		dbHost:             get("DB_HOST", "postgres"),
		dbPort:             get("DB_PORT", "5432"),
		dbName:             get("DB_NAME", "orders"),
		dbUser:             get("DB_USER", "orders_app"),
		dbPassword:         env("DB_PASSWORD"),
		poolSize:           int32(poolSize),
		lifetimeMin:        time.Duration(lifetimeMin * float64(time.Second)),
		lifetimeMax:        time.Duration(lifetimeMax * float64(time.Second)),
		statementTimeoutMs: timeout,
	}, nil
}

// poolConfig opens connections lazily and retires each one after a jittered lifetime, so a
// change on the database side reaches each replica at its own time.
func (c config) poolConfig() (*pgxpool.Config, error) {
	address := url.URL{
		Scheme: "postgres",
		User:   url.UserPassword(c.dbUser, c.dbPassword),
		Host:   net.JoinHostPort(c.dbHost, c.dbPort),
		Path:   "/" + c.dbName,
		RawQuery: url.Values{
			"connect_timeout":   {"2"},
			"application_name":  {serviceName},
			"statement_timeout": {strconv.Itoa(c.statementTimeoutMs)},
		}.Encode(),
	}
	pool, err := pgxpool.ParseConfig(address.String())
	if err != nil {
		return nil, err
	}
	pool.MaxConns = c.poolSize
	pool.MinConns = c.poolSize
	pool.MaxConnLifetime = c.lifetimeMin
	pool.MaxConnLifetimeJitter = c.lifetimeMax - c.lifetimeMin
	pool.HealthCheckPeriod = 5 * time.Second
	return pool, nil
}

// orderStore is the part of the database the handlers need.
type orderStore interface {
	place(ctx context.Context, clientRef string, productID, quantity int) (int64, string, error)
	openConnections() float64
}

type pgStore struct{ pool *pgxpool.Pool }

func (s pgStore) place(ctx context.Context, clientRef string, productID, quantity int) (int64, string, error) {
	ctx, span := otel.Tracer(serviceName).Start(ctx, "INSERT orders", trace.WithSpanKind(trace.SpanKindClient),
		trace.WithAttributes(attribute.String("db.system.name", "postgresql"),
			attribute.String("db.operation.name", "INSERT"), attribute.String("db.collection.name", "orders")))
	defer span.End()
	var id int64
	var status string
	err := s.pool.QueryRow(ctx, placeOrderSQL, clientRef, productID, quantity).Scan(&id, &status)
	if err != nil {
		span.RecordError(err)
		span.SetStatus(codes.Error, err.Error())
	}
	return id, status, err
}

func (s pgStore) openConnections() float64 {
	return float64(s.pool.Stat().TotalConns())
}

type orderRequest struct {
	ProductID *int    `json:"product_id"`
	Quantity  *int    `json:"quantity"`
	ClientRef *string `json:"client_ref"`
}

type metrics struct {
	requests *prometheus.CounterVec
	dbErrors prometheus.Counter
}

func newMetrics(registry prometheus.Registerer, store orderStore) metrics {
	m := metrics{
		requests: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "http_requests_total", Help: "Requests served",
		}, []string{"route", "status"}),
		dbErrors: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "db_errors_total", Help: "Database errors",
		}),
	}
	registry.MustRegister(m.requests, m.dbErrors, prometheus.NewGaugeFunc(prometheus.GaugeOpts{
		Name: "db_connections_open", Help: "Open pool connections",
	}, store.openConnections))
	return m
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(value); err != nil {
		slog.Warn("could not write the response", "error", err)
	}
}

func handlePlaceOrder(store orderStore, m metrics) http.HandlerFunc {
	respond := func(w http.ResponseWriter, status int, value any) {
		m.requests.WithLabelValues("/orders", strconv.Itoa(status)).Inc()
		writeJSON(w, status, value)
	}
	return func(w http.ResponseWriter, r *http.Request) {
		if os.Getenv("BAD_RELEASE") == "1" {
			respond(w, http.StatusServiceUnavailable, map[string]string{"error": "order write unavailable"})
			return
		}
		if os.Getenv("BAD_RELEASE") == "2" {
			select {
			case <-time.After(6 * time.Second):
			case <-r.Context().Done():
				return
			}
			respond(w, http.StatusServiceUnavailable, map[string]string{"error": "order write timed out"})
			return
		}
		var body orderRequest
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16)).Decode(&body); err != nil {
			respond(w, http.StatusBadRequest, map[string]string{"error": "bad request"})
			return
		}
		quantity := 1
		if body.Quantity != nil {
			quantity = *body.Quantity
		}
		if body.ProductID == nil || body.ClientRef == nil || *body.ClientRef == "" || quantity < 1 {
			respond(w, http.StatusBadRequest, map[string]string{"error": "bad request"})
			return
		}

		ctx, cancel := context.WithTimeout(r.Context(), 4*time.Second)
		defer cancel()
		id, status, err := store.place(ctx, *body.ClientRef, *body.ProductID, quantity)
		if err != nil {
			var pgError *pgconn.PgError
			if errors.As(err, &pgError) && pgError.Code == foreignKeyViolation {
				respond(w, http.StatusBadRequest, map[string]string{"error": "unknown product"})
				return
			}
			m.dbErrors.Inc()
			slog.Error("POST /orders failed", "error", err, "trace.id", activeTraceID(ctx, ""))
			respond(w, http.StatusInternalServerError, map[string]string{"error": "internal error"})
			return
		}
		respond(w, http.StatusCreated, map[string]any{
			"order_id": id, "client_ref": *body.ClientRef, "status": status,
		})
	}
}

// handleHealth reports process liveness only. A failing database does not change this answer.
func handleHealth(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

// handleExport holds one database connection while preparing a full order export.
func handleExport(pool *pgxpool.Pool) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
		defer cancel()
		ctx, span := otel.Tracer(serviceName).Start(ctx, "SELECT orders export", trace.WithSpanKind(trace.SpanKindClient),
			trace.WithAttributes(attribute.String("db.system.name", "postgresql"),
				attribute.String("db.operation.name", "SELECT"), attribute.String("db.collection.name", "orders")))
		defer span.End()
		var count int
		if err := pool.QueryRow(ctx, "SELECT count(*) FROM orders, pg_sleep(1.5)").Scan(&count); err != nil {
			span.RecordError(err)
			span.SetStatus(codes.Error, err.Error())
			slog.Error("GET /orders/export failed", "error", err, "trace.id", activeTraceID(ctx, ""))
			writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "export failed"})
			return
		}
		writeJSON(w, http.StatusOK, map[string]int{"orders": count})
	}
}

func newMux(store orderStore, registry *prometheus.Registry) *http.ServeMux {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /orders", handlePlaceOrder(store, newMetrics(registry, store)))
	mux.HandleFunc("GET /healthz", handleHealth)
	mux.Handle("GET /metrics", promhttp.HandlerFor(registry, promhttp.HandlerOpts{}))
	return mux
}

type statusWriter struct {
	http.ResponseWriter
	status int
}

func (w *statusWriter) WriteHeader(status int) {
	w.status = status
	w.ResponseWriter.WriteHeader(status)
}

func logRequest(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/healthz" || r.URL.Path == "/metrics" {
			next.ServeHTTP(w, r)
			return
		}
		parent := otel.GetTextMapPropagator().Extract(r.Context(), propagation.HeaderCarrier(r.Header))
		ctx, span := otel.Tracer(serviceName).Start(parent, r.Method+" "+r.URL.Path,
			trace.WithSpanKind(trace.SpanKindServer),
			trace.WithAttributes(attribute.String("http.request.method", r.Method),
				attribute.String("url.path", r.URL.Path)))
		defer span.End()
		r = r.WithContext(ctx)
		started := time.Now()
		wrapped := &statusWriter{ResponseWriter: w, status: http.StatusOK}
		next.ServeHTTP(wrapped, r)
		span.SetAttributes(attribute.Int("http.response.status_code", wrapped.status))
		outcome := "success"
		if wrapped.status >= 400 {
			outcome = "failure"
		}
		if wrapped.status >= 500 {
			span.SetStatus(codes.Error, http.StatusText(wrapped.status))
		}
		slog.Info("request", "url.path", r.URL.Path, "http.request.method", r.Method,
			"http.response.status_code", wrapped.status, "event.outcome", outcome,
			"event.duration", time.Since(started).Nanoseconds(),
			"client.application.name", r.Header.Get("X-Client-Application"),
			"trace.id", activeTraceID(ctx, r.Header.Get("X-Trace-Id")))
	})
}

func run() error {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil)).With(
		"service.name", serviceName, "service.version", os.Getenv("SERVICE_VERSION"))
	slog.SetDefault(logger)

	cfg, err := loadConfig(os.Getenv)
	if err != nil {
		return err
	}
	poolConfig, err := cfg.poolConfig()
	if err != nil {
		return fmt.Errorf("could not read the database settings: %w", err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	shutdownTracing, err := initTracing(ctx)
	if err != nil {
		return fmt.Errorf("could not start tracing: %w", err)
	}
	defer func() {
		flush, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := shutdownTracing(flush); err != nil {
			slog.Warn("could not flush traces", "error", err)
		}
	}()

	pool, err := pgxpool.NewWithConfig(ctx, poolConfig)
	if err != nil {
		return fmt.Errorf("could not create the connection pool: %w", err)
	}
	defer pool.Close()

	mux := newMux(pgStore{pool}, prometheus.NewRegistry())
	mux.HandleFunc("GET /orders/export", handleExport(pool))
	mux.HandleFunc("GET /orders/report", handleExport(pool))
	server := &http.Server{
		Addr:              cfg.listen,
		Handler:           logRequest(mux),
		ReadHeaderTimeout: 5 * time.Second,
	}
	failed := make(chan error, 1)
	go func() { failed <- server.ListenAndServe() }()
	slog.Info("listening", "address", cfg.listen, "replica", os.Getenv("HOSTNAME"))

	select {
	case err := <-failed:
		return err
	case <-ctx.Done():
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return server.Shutdown(shutdown)
}

func main() {
	if err := run(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		slog.Error("stopped", "error", err)
		os.Exit(1)
	}
}
