CREATE TABLE employees (
    employee_id   text PRIMARY KEY CHECK (employee_id ~ '^E[0-9]{3}$'),
    full_name     text NOT NULL,
    department    text NOT NULL,
    job_title     text NOT NULL,
    location      text NOT NULL,
    manager_id    text REFERENCES employees,
    hire_date     date NOT NULL,
    -- Sensitive: the helpdesk role below cannot read these columns.
    salary        numeric(10, 2) NOT NULL,
    national_id   text NOT NULL,
    home_address  text NOT NULL
);

CREATE TABLE leave_balances (
    employee_id    text NOT NULL REFERENCES employees,
    leave_year     int  NOT NULL,
    leave_type     text NOT NULL CHECK (leave_type IN ('annual', 'sick')),
    entitled_days  numeric(4, 1) NOT NULL,
    used_days      numeric(4, 1) NOT NULL DEFAULT 0,
    PRIMARY KEY (employee_id, leave_year, leave_type)
);

CREATE TABLE leave_requests (
    request_id   int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    employee_id  text NOT NULL REFERENCES employees,
    leave_type   text NOT NULL,
    start_date   date NOT NULL,
    end_date     date NOT NULL,
    status       text NOT NULL CHECK (status IN ('pending', 'approved', 'rejected'))
);

CREATE TABLE it_assets (
    asset_tag      text PRIMARY KEY,
    employee_id    text NOT NULL REFERENCES employees,
    asset_type     text NOT NULL,
    model          text NOT NULL,
    assigned_date  date NOT NULL
);

CREATE TABLE tickets (
    ticket_id    int GENERATED ALWAYS AS IDENTITY (START WITH 1001) PRIMARY KEY,
    employee_id  text NOT NULL REFERENCES employees,
    category     text NOT NULL CHECK (category IN ('HR', 'IT')),
    summary      text NOT NULL CHECK (length(summary) BETWEEN 5 AND 500),
    priority     text NOT NULL CHECK (priority IN ('low', 'medium', 'high')),
    status       text NOT NULL DEFAULT 'open',
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- The MCP server signs in as this role. It has column-level access only, so
-- salary, national_id and home_address stay unreadable whatever the LLM asks for.
\getenv helpdesk_password HELPDESK_DB_PASSWORD
CREATE ROLE helpdesk LOGIN PASSWORD :'helpdesk_password';
GRANT SELECT (employee_id, full_name, department, job_title, location, manager_id, hire_date)
    ON employees TO helpdesk;
GRANT SELECT ON leave_balances, leave_requests, it_assets TO helpdesk;
GRANT SELECT, INSERT ON tickets TO helpdesk;
