-- 标样批号撤销：冻结受污染参考谱、停判受牵连跑次、停用已出分与已封袋、召回单幂等可恢复
CREATE TABLE revoked_reference_batches (
    batch_code text PRIMARY KEY,
    revoked_by text NOT NULL,
    revoked_at timestamptz NOT NULL DEFAULT now(),
    reason text NOT NULL CHECK (char_length(reason) BETWEEN 4 AND 300),
    request_digest text NOT NULL UNIQUE CHECK (length(request_digest) = 64)
);

CREATE TABLE recalled_reference_traces (
    bench_code text NOT NULL,
    revision integer NOT NULL,
    trace_code text NOT NULL,
    batch_code text NOT NULL REFERENCES revoked_reference_batches(batch_code),
    recalled_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (bench_code,revision,trace_code),
    FOREIGN KEY (bench_code,revision,trace_code)
        REFERENCES reference_traces(bench_code,revision,trace_code)
);

CREATE TABLE recall_orders (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_code text NOT NULL REFERENCES revoked_reference_batches(batch_code),
    request_digest text NOT NULL CHECK (length(request_digest) = 64),
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'counting' CHECK (status IN ('counting','delivered')),
    affected_run_count integer NOT NULL DEFAULT 0,
    affected_bag_count integer NOT NULL DEFAULT 0,
    created_by text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    delivered_at timestamptz,
    delivered_by text,
    UNIQUE (batch_code, request_digest),
    CHECK ((status = 'delivered') = (delivered_at IS NOT NULL)),
    CHECK ((status = 'delivered') = (delivered_by IS NOT NULL))
);

CREATE TABLE recall_order_runs (
    order_id bigint NOT NULL REFERENCES recall_orders(id),
    run_code text NOT NULL REFERENCES torque_runs(code),
    bag_serial text,
    phase_snapshot text NOT NULL,
    sealed_snapshot boolean NOT NULL DEFAULT false,
    PRIMARY KEY (order_id, run_code)
);
CREATE INDEX recall_order_runs_run ON recall_order_runs(run_code);

-- 已出分：保留原读数与分数，仅标记停用，原档案仍可查
ALTER TABLE torque_findings ADD COLUMN revoked_at timestamptz;

-- 已封袋：袋标停用，原件保留；停用后不能再封新袋
ALTER TABLE sealed_run_packets ADD COLUMN revoked_at timestamptz;
