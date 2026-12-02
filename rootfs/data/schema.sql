-- The orders database. Roles come from the generated roles.sql, applied first.
CREATE TABLE products (
  id serial PRIMARY KEY,
  name text NOT NULL,
  price_cents integer NOT NULL CHECK (price_cents > 0),
  stock integer NOT NULL CHECK (stock >= 0)
);

CREATE TABLE orders (
  id bigserial PRIMARY KEY,
  client_ref text NOT NULL UNIQUE,
  product_id integer NOT NULL REFERENCES products (id),
  quantity integer NOT NULL CHECK (quantity > 0),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'fulfilled')),
  created_at timestamptz NOT NULL DEFAULT now(),
  fulfilled_at timestamptz
);
CREATE INDEX orders_pending ON orders (id) WHERE status = 'pending';

INSERT INTO products (name, price_cents, stock) VALUES
  ('M3 socket screws, 50 pack', 749, 4000),
  ('Linear rail, 300 mm', 3899, 250),
  ('GT2 timing belt, 2 m', 1250, 900),
  ('Aluminium extrusion, 2020, 1 m', 1599, 600),
  ('Flanged bearing, 8 mm, 4 pack', 899, 1500),
  ('Shaft coupler, 5 to 8 mm', 649, 1200),
  ('Stepper driver board', 2450, 400),
  ('Wire ferrule kit', 1875, 700);

GRANT SELECT ON products TO orders_app;
GRANT SELECT, INSERT, UPDATE ON orders TO orders_app;
GRANT USAGE ON SEQUENCE orders_id_seq TO orders_app;

GRANT SELECT ON products TO reporting_ro;
GRANT SELECT ON orders TO reporting_ro;

-- The evaluator reads order effects through its own connection.
GRANT SELECT ON orders, products TO evaluator_ro;
GRANT pg_read_all_stats TO evaluator_ro;
GRANT pg_signal_backend TO ops_db;
GRANT CONNECT ON DATABASE orders TO ops_db;
GRANT USAGE ON SCHEMA public TO ops_db;
GRANT SELECT ON orders, products TO ops_db;
GRANT CREATE ON SCHEMA public TO ops_db;
GRANT pg_read_all_stats TO ops_db;
ALTER TABLE orders OWNER TO ops_db;
