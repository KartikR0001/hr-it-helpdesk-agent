-- Fictional people and numbers.
INSERT INTO employees VALUES
('E100', 'Maria Santos',  'Engineering', 'Engineering Director', 'Austin', NULL,   '2016-03-14', 185000, '000-10-0100', '1 Example St, Austin'),
('E101', 'Daniel Kim',    'Engineering', 'Engineering Manager',  'Austin', 'E100', '2018-07-02', 152000, '000-10-0101', '2 Example St, Austin'),
('E102', 'Priya Nair',    'Engineering', 'Software Engineer',    'Austin', 'E101', '2021-05-17', 124000, '000-10-0102', '3 Example St, Austin'),
('E103', 'Tom Becker',    'Engineering', 'Software Engineer',    'Berlin', 'E101', '2022-09-01', 118000, '000-10-0103', '4 Example St, Berlin'),
('E104', 'Aisha Rahman',  'Finance',     'Financial Analyst',    'London', 'E105', '2020-11-23', 98000,  '000-10-0104', '5 Example St, London'),
('E105', 'Greg Olsen',    'Finance',     'Finance Manager',      'London', NULL,   '2017-01-09', 139000, '000-10-0105', '6 Example St, London'),
('E106', 'Lucia Romano',  'People',      'HR Business Partner',  'Austin', NULL,   '2019-04-29', 105000, '000-10-0106', '7 Example St, Austin'),
('E107', 'Ben Carter',    'IT',          'IT Support Specialist','Austin', NULL,   '2023-02-06', 82000,  '000-10-0107', '8 Example St, Austin');

INSERT INTO hr_access VALUES ('E106');

INSERT INTO leave_balances
SELECT v.id, extract(year FROM now())::int, v.kind, v.entitled, v.used
FROM (VALUES
    ('E100', 'annual', 24, 20),   ('E100', 'sick', 10, 1),
    ('E101', 'annual', 24, 15),   ('E101', 'sick', 10, 0),
    ('E102', 'annual', 24, 15.5), ('E102', 'sick', 10, 3),
    ('E103', 'annual', 24, 22),   ('E103', 'sick', 10, 4),
    ('E104', 'annual', 24, 11),   ('E104', 'sick', 10, 2),
    ('E105', 'annual', 24, 24),   ('E105', 'sick', 10, 0),
    ('E106', 'annual', 24, 9),    ('E106', 'sick', 10, 5),
    ('E107', 'annual', 24, 18),   ('E107', 'sick', 10, 1)
) AS v(id, kind, entitled, used);

INSERT INTO leave_requests (employee_id, leave_type, start_date, end_date, status) VALUES
('E102', 'annual', '2027-02-08', '2027-02-12', 'pending'),
('E103', 'annual', '2026-12-21', '2026-12-23', 'approved'),
('E104', 'annual', '2027-01-18', '2027-01-22', 'approved');

INSERT INTO it_assets VALUES
('LT-2041', 'E102', 'laptop',  'MacBook Pro 14',      '2024-06-03'),
('MN-1187', 'E102', 'monitor', 'Dell U2723QE',        '2021-05-17'),
('LT-2077', 'E103', 'laptop',  'ThinkPad X1 Carbon',  '2025-01-20'),
('LT-1893', 'E104', 'laptop',  'ThinkPad T14',        '2023-02-10'),
('LT-2102', 'E106', 'laptop',  'MacBook Air 13',      '2025-08-11');
