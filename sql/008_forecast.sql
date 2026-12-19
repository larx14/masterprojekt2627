CREATE TABLE IF NOT EXISTS public.forecast (
    company TEXT NOT NULL,
    item_code TEXT NOT NULL,
    stock_uom TEXT NOT NULL,

    week_start DATE NOT NULL,

    base_per_day NUMERIC NOT NULL
        CHECK (base_per_day > 0
            AND base_per_day < 'Infinity'::numeric),

    adjustment_factor NUMERIC NOT NULL
        CHECK (adjustment_factor BETWEEN 0.75 AND 1.50),

    per_day NUMERIC NOT NULL
        CHECK (per_day > 0
            AND per_day < 'Infinity'::numeric),

    daily_standard_deviation NUMERIC NOT NULL
        CHECK (daily_standard_deviation >= 0
            AND daily_standard_deviation < 'Infinity'::numeric),

    lead_time_days INTEGER NOT NULL
        CHECK (lead_time_days > 0),

    safety_stock NUMERIC NOT NULL
        CHECK (safety_stock >= 0
            AND safety_stock < 'Infinity'::numeric),

    reorder_point NUMERIC NOT NULL
        CHECK (reorder_point > 0
            AND reorder_point < 'Infinity'::numeric),

    history_start DATE NOT NULL,
    history_end_exclusive DATE NOT NULL,

    reason TEXT NOT NULL,
    calculated_at TIMESTAMPTZ NOT NULL,

    PRIMARY KEY (company, item_code, week_start),

    CHECK (EXTRACT(ISODOW FROM week_start) = 1),
    CHECK (history_start < history_end_exclusive),
    CHECK (history_end_exclusive <= week_start),
    CHECK (length(trim(reason)) > 0)
);