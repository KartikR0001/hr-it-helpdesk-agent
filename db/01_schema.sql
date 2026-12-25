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

-- Who the current transaction is for. The MCP server sets it from the verified token.
-- With no caller it is NULL, which matches no row.
CREATE FUNCTION caller_id() RETURNS text LANGUAGE sql STABLE
    RETURN nullif(current_setting('app.employee_id', true), '');

CREATE TABLE tickets (
    ticket_id    int GENERATED ALWAYS AS IDENTITY (START WITH 1001) PRIMARY KEY,
    employee_id  text NOT NULL DEFAULT caller_id() REFERENCES employees,
    category     text NOT NULL CHECK (category IN ('HR', 'IT')),
    summary      text NOT NULL CHECK (length(summary) BETWEEN 5 AND 500),
    priority     text NOT NULL CHECK (priority IN ('low', 'medium', 'high')),
    status       text NOT NULL DEFAULT 'open',
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- HR staff may see everyone. An explicit list, so that joining a department grants nothing.
CREATE TABLE hr_access (
    employee_id  text PRIMARY KEY REFERENCES employees
);

-- Every lookup, allowed or refused. "Refused" includes employees that do not exist.
CREATE TABLE access_log (
    log_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    logged_at  timestamptz NOT NULL DEFAULT now(),
    caller     text NOT NULL DEFAULT caller_id(),
    tool       text NOT NULL,
    target     text NOT NULL,
    allowed    boolean NOT NULL
);

-- The MCP server signs in as this role. It has column-level access only, so
-- salary, national_id and home_address stay unreadable whatever the LLM asks for.
\getenv helpdesk_password HELPDESK_DB_PASSWORD
CREATE ROLE helpdesk LOGIN PASSWORD :'helpdesk_password';
GRANT SELECT (employee_id, full_name, department, job_title, location, manager_id, hire_date)
    ON employees TO helpdesk;
GRANT SELECT ON leave_balances, leave_requests, it_assets TO helpdesk;
-- No INSERT on tickets.employee_id or access_log.caller: both always come from caller_id().
GRANT SELECT, INSERT (category, summary, priority) ON tickets TO helpdesk;
GRANT INSERT (tool, target, allowed) ON access_log TO helpdesk;

-- These two run as their owner, because the helpdesk role cannot read what they check.
CREATE FUNCTION caller_is_hr() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp
    RETURN EXISTS (SELECT 1 FROM hr_access WHERE employee_id = caller_id());

-- Employees may know their manager's name, but cannot see the manager's row.
CREATE FUNCTION manager_name(of_employee text) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, public, pg_temp
    RETURN (
        SELECT m.full_name FROM employees e JOIN employees m ON m.employee_id = e.manager_id
        WHERE e.employee_id = of_employee
          AND (e.employee_id = caller_id() OR e.manager_id = caller_id() OR caller_is_hr())
    );

-- Row-level security: employees see themselves, managers also their direct reports, HR everyone.
-- The employees policy looks only at the row itself, so it never queries its own table.
ALTER TABLE employees ENABLE ROW LEVEL SECURITY;
CREATE POLICY visible ON employees FOR SELECT
    USING (employee_id = caller_id() OR manager_id = caller_id() OR caller_is_hr());

-- The subqueries below go through the employees policy, so the rule is written only once.
ALTER TABLE leave_balances ENABLE ROW LEVEL SECURITY;
CREATE POLICY visible ON leave_balances FOR SELECT
    USING (employee_id IN (SELECT employee_id FROM employees));
ALTER TABLE leave_requests ENABLE ROW LEVEL SECURITY;
CREATE POLICY visible ON leave_requests FOR SELECT
    USING (employee_id IN (SELECT employee_id FROM employees));
ALTER TABLE it_assets ENABLE ROW LEVEL SECURITY;
CREATE POLICY visible ON it_assets FOR SELECT
    USING (employee_id IN (SELECT employee_id FROM employees));
ALTER TABLE tickets ENABLE ROW LEVEL SECURITY;
CREATE POLICY visible ON tickets FOR SELECT
    USING (employee_id IN (SELECT employee_id FROM employees));
CREATE POLICY own ON tickets FOR INSERT
    WITH CHECK (employee_id = caller_id());
