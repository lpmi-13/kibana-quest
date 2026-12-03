package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/prometheus/client_golang/prometheus"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

type fakeStore struct {
	err       error
	placed    []string
	quantity  int
	connected float64
}

func (f *fakeStore) place(_ context.Context, ref string, _, quantity int) (int64, string, error) {
	if f.err != nil {
		return 0, "", f.err
	}
	f.placed = append(f.placed, ref)
	f.quantity = quantity
	return 41, "pending", nil
}

func (f *fakeStore) openConnections() float64 { return f.connected }

func serve(store orderStore, method, path, body string) *httptest.ResponseRecorder {
	recorder := httptest.NewRecorder()
	request := httptest.NewRequest(method, path, strings.NewReader(body))
	newMux(store, prometheus.NewRegistry()).ServeHTTP(recorder, request)
	return recorder
}

func TestPlacingAnOrderEchoesItsReference(t *testing.T) {
	store := &fakeStore{}
	response := serve(store, http.MethodPost, "/orders", `{"product_id":1,"quantity":2,"client_ref":"abc"}`)
	if response.Code != http.StatusCreated {
		t.Fatalf("status %d: %s", response.Code, response.Body)
	}
	var answer map[string]any
	if err := json.Unmarshal(response.Body.Bytes(), &answer); err != nil {
		t.Fatal(err)
	}
	// The evaluator needs a whole number and the reference it sent, or it reads the answer as unknown.
	if answer["order_id"] != float64(41) || answer["client_ref"] != "abc" || answer["status"] != "pending" {
		t.Fatalf("answer %v", answer)
	}
	if store.quantity != 2 {
		t.Fatalf("quantity %d", store.quantity)
	}
}

func TestBadReleaseFailsOrderWritesWithoutTouchingTheDatabase(t *testing.T) {
	t.Setenv("BAD_RELEASE", "1")
	store := &fakeStore{}
	response := serve(store, http.MethodPost, "/orders", `{"product_id":1,"client_ref":"abc"}`)
	if response.Code != http.StatusServiceUnavailable {
		t.Fatalf("status %d", response.Code)
	}
	if len(store.placed) != 0 {
		t.Fatal("the faulty release wrote an order")
	}
}

func TestQuantityDefaultsToOne(t *testing.T) {
	store := &fakeStore{}
	serve(store, http.MethodPost, "/orders", `{"product_id":1,"client_ref":"abc"}`)
	if store.quantity != 1 {
		t.Fatalf("quantity %d", store.quantity)
	}
}

func TestBadOrdersAreRefusedWithoutTouchingTheDatabase(t *testing.T) {
	for _, body := range []string{
		``, `not json`, `{}`, `{"product_id":1}`, `{"client_ref":"abc"}`,
		`{"product_id":1,"client_ref":""}`, `{"product_id":1,"client_ref":"a","quantity":0}`,
		`{"product_id":"one","client_ref":"a"}`,
	} {
		store := &fakeStore{}
		response := serve(store, http.MethodPost, "/orders", body)
		if response.Code != http.StatusBadRequest {
			t.Errorf("%q: status %d", body, response.Code)
		}
		if len(store.placed) != 0 {
			t.Errorf("%q reached the database", body)
		}
	}
}

func TestAnUnknownProductIsTheCustomersError(t *testing.T) {
	store := &fakeStore{err: &pgconn.PgError{Code: foreignKeyViolation}}
	response := serve(store, http.MethodPost, "/orders", `{"product_id":99,"client_ref":"abc"}`)
	if response.Code != http.StatusBadRequest {
		t.Fatalf("status %d", response.Code)
	}
}

func TestDatabaseFailureIsAServerErrorThatHidesTheDetail(t *testing.T) {
	secret := "password authentication failed for user"
	store := &fakeStore{err: errors.New(secret)}
	response := serve(store, http.MethodPost, "/orders", `{"product_id":1,"client_ref":"abc"}`)
	if response.Code != http.StatusInternalServerError {
		t.Fatalf("status %d", response.Code)
	}
	if strings.Contains(response.Body.String(), secret) {
		t.Fatal("a customer can see the database error")
	}
}

func TestHealthIgnoresTheDatabase(t *testing.T) {
	store := &fakeStore{err: errors.New("database is down")}
	if response := serve(store, http.MethodGet, "/healthz", ""); response.Code != http.StatusOK {
		t.Fatalf("status %d", response.Code)
	}
}

func TestMetricsCountResponsesAndDatabaseErrors(t *testing.T) {
	store := &fakeStore{err: errors.New("no"), connected: 2}
	mux := newMux(store, prometheus.NewRegistry())
	mux.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest(http.MethodPost, "/orders", strings.NewReader(`{"product_id":1,"client_ref":"a"}`)))
	recorder := httptest.NewRecorder()
	mux.ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	for _, want := range []string{
		`http_requests_total{route="/orders",status="500"} 1`,
		`db_errors_total 1`,
		`db_connections_open 2`,
	} {
		if !strings.Contains(recorder.Body.String(), want) {
			t.Errorf("metrics lack %q:\n%s", want, recorder.Body)
		}
	}
}

func TestOnlyPostIsRouted(t *testing.T) {
	if response := serve(&fakeStore{}, http.MethodGet, "/orders", ""); response.Code != http.StatusMethodNotAllowed {
		t.Fatalf("status %d", response.Code)
	}
}

func TestRequestSpanKeepsTheIncomingTrace(t *testing.T) {
	oldProvider := otel.GetTracerProvider()
	oldPropagator := otel.GetTextMapPropagator()
	exporter := tracetest.NewInMemoryExporter()
	provider := sdktrace.NewTracerProvider(sdktrace.WithSyncer(exporter))
	otel.SetTracerProvider(provider)
	otel.SetTextMapPropagator(propagation.TraceContext{})
	t.Cleanup(func() {
		otel.SetTracerProvider(oldProvider)
		otel.SetTextMapPropagator(oldPropagator)
		_ = provider.Shutdown(context.Background())
	})

	request := httptest.NewRequest(http.MethodPost, "/orders", strings.NewReader(`{"product_id":1,"client_ref":"abc"}`))
	request.Header.Set("traceparent", "00-0123456789abcdef0123456789abcdef-1234567890abcdef-01")
	request.Header.Set("X-Trace-Id", "0123456789abcdef0123456789abcdef")
	response := httptest.NewRecorder()
	logRequest(newMux(&fakeStore{}, prometheus.NewRegistry())).ServeHTTP(response, request)
	if response.Code != http.StatusCreated {
		t.Fatalf("status %d", response.Code)
	}
	spans := exporter.GetSpans()
	if len(spans) != 1 || spans[0].Name != "POST /orders" {
		t.Fatalf("request spans: %#v", spans)
	}
	if got := spans[0].SpanContext.TraceID().String(); got != "0123456789abcdef0123456789abcdef" {
		t.Fatalf("trace id %s", got)
	}
	if got := spans[0].Parent.SpanID().String(); got != "1234567890abcdef" {
		t.Fatalf("parent span id %s", got)
	}
}

func env(values map[string]string) func(string) string {
	return func(name string) string { return values[name] }
}

func TestLifetimesBecomeAJitteredRange(t *testing.T) {
	cfg, err := loadConfig(env(map[string]string{
		"DB_PASSWORD": "p@ss/word:with#marks", "DB_POOL_SIZE": "3",
		"DB_CONN_MAX_LIFETIME_MIN_SECONDS": "6", "DB_CONN_MAX_LIFETIME_MAX_SECONDS": "9",
	}))
	if err != nil {
		t.Fatal(err)
	}
	pool, err := cfg.poolConfig()
	if err != nil {
		t.Fatal(err)
	}
	if pool.MaxConnLifetime != 6*time.Second || pool.MaxConnLifetimeJitter != 3*time.Second {
		t.Fatalf("lifetime %s jitter %s", pool.MaxConnLifetime, pool.MaxConnLifetimeJitter)
	}
	if pool.MaxConns != 3 || pool.ConnConfig.Password != "p@ss/word:with#marks" {
		t.Fatalf("pool settings not applied: %d conns", pool.MaxConns)
	}
	if pool.ConnConfig.RuntimeParams["application_name"] != serviceName {
		t.Fatalf("the evaluator finds this service by application name: %v", pool.ConnConfig.RuntimeParams)
	}
	if pool.ConnConfig.RuntimeParams["statement_timeout"] != "2000" {
		t.Fatalf("no statement timeout: %v", pool.ConnConfig.RuntimeParams)
	}
}

func TestBadSettingsAreRefused(t *testing.T) {
	for _, bad := range []map[string]string{
		{"DB_POOL_SIZE": "0"},
		{"DB_POOL_SIZE": "many"},
		{"DB_CONN_MAX_LIFETIME_MIN_SECONDS": "soon"},
		{"DB_CONN_MAX_LIFETIME_MIN_SECONDS": "90", "DB_CONN_MAX_LIFETIME_MAX_SECONDS": "60"},
	} {
		if _, err := loadConfig(env(bad)); err == nil {
			t.Errorf("%v was accepted", bad)
		}
	}
}
