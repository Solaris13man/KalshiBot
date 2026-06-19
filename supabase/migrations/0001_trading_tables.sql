-- Kalshi weather trading bot — trading tables (spec §8).
-- RLS is enabled; the bot connects with the service role key (bypasses RLS).
-- Keep the service role key server-side only. Do NOT co-mingle these tables
-- with the Homestead Finder production DB — use a dedicated project/schema.

create table if not exists bot_runs (
  id            uuid primary key default gen_random_uuid(),
  started_at    timestamptz not null default now(),
  finished_at   timestamptz,
  status        text not null,            -- 'ok' | 'error' | 'halted' | 'running'
  orders_placed int  not null default 0,
  realized_pnl  numeric,
  notes         text
);

create table if not exists trade_log (
  id              uuid primary key default gen_random_uuid(),
  run_id          uuid references bot_runs(id),
  created_at      timestamptz not null default now(),
  city            text not null,
  station         text not null,          -- NWS settlement station, e.g. KNYC
  market_ticker   text not null,
  range_low       numeric,
  range_high      numeric,
  modeled_prob    numeric not null,
  implied_prob    numeric not null,
  spread          numeric,
  modeled_fee     numeric,
  net_edge        numeric not null,
  side            text not null,          -- 'yes' | 'no'
  size_contracts  int,
  size_notional   numeric,
  fill_price      numeric,
  client_order_id text unique,
  status          text not null default 'filled',  -- 'filled' | 'settled'
  settled_high    numeric,
  outcome         text,                   -- 'win' | 'loss'
  realized_pnl    numeric
);

create index if not exists trade_log_status_idx on trade_log (status);
create index if not exists trade_log_created_at_idx on trade_log (created_at);

alter table bot_runs  enable row level security;
alter table trade_log enable row level security;
