CREATE TABLE measurements (
    measurement_id UUID PRIMARY KEY,
    download_mbps DOUBLE PRECISION NOT NULL CHECK (download_mbps > 0 AND download_mbps <= 100000),
    upload_mbps DOUBLE PRECISION NOT NULL CHECK (upload_mbps > 0 AND upload_mbps <= 100000),
    ping_ms DOUBLE PRECISION NOT NULL CHECK (ping_ms > 0 AND ping_ms <= 100000),
    jitter_ms DOUBLE PRECISION NOT NULL CHECK (jitter_ms >= 0 AND jitter_ms <= 100000),
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ NOT NULL CHECK (ended_at >= started_at),
    received_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    duration_ms INTEGER NOT NULL CHECK (duration_ms > 0 AND duration_ms <= 300000),
    network_type TEXT NOT NULL CHECK (network_type IN ('unknown','wifi','4g','5g','ethernet')),
    device_platform TEXT NOT NULL CHECK (device_platform IN ('ios','android','desktop','other')),
    browser_family TEXT NOT NULL CHECK (browser_family IN ('safari','chrome','firefox','edge','other')),
    engine_version TEXT NOT NULL,
    test_point_id TEXT NOT NULL,
    requested_config JSONB NOT NULL,
    payload_hash CHAR(64) NOT NULL
);
CREATE INDEX measurements_received_at_idx ON measurements (received_at DESC, measurement_id);
CREATE INDEX measurements_network_time_idx ON measurements (network_type, received_at DESC);
