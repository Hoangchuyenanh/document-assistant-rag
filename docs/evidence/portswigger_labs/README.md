# PortSwigger Web Security Academy — Lab Notes (Goal 2)

Summary of the six solved Apprentice labs (screenshots saved in this folder and uploaded to the Goal 2 Portfolium entry), their root causes, defences, and links to my Document Assistant API.

## 1. Lab-by-Lab Breakdown

| # | Lab & Screenshot | Exploit / Payload | Root Cause | Core Defence & Project Link |
|---|---|---|---|---|
| 1 | **SQL injection in WHERE clause allowing retrieval of hidden data** (`goal2_lab1_sqli_hidden-data_solved.png`) | Appended `' OR 1=1--` to `/filter?category=Gifts`, closing the string and commenting out `AND released = 1` to expose unreleased items. | User input concatenated directly into a SQL query, letting input alter query logic. | Use parameterized queries (`WHERE category = ? AND released = 1`), allow-list valid categories, use a least-privilege DB account, and hide raw SQL errors. |
| 2 | **SQL injection allowing login bypass** (`goal2_lab2_sqli_login-bypass_solved.png`) | Entered `administrator'--` as username, commenting out `AND password = '...'` to log in as admin without a password. | SQL string concatenation combined with checking both username and password inside a single SQL query. | Use parameterized queries; fetch the user by username and verify password hashes in application code (`bcrypt`/`Argon2`); apply rate limiting and MFA for privileged accounts. |
| 3 | **Username enumeration via different responses** (`goal2_lab3_username-enumeration_solved.png`) | Used Burp Intruder to distinguish `"Invalid username"` from `"Incorrect password"`, identifying a valid username before brute-forcing the password. | Login responses leaked whether an account existed via distinct error messages (or status/length/timing), with no attempt throttling. | Return one generic message (`"Invalid username or password"`), keep response status/length/timing uniform (run dummy hash), and enforce rate limiting/lockout/MFA. **Repo link:** `/ask` returns the same `401` (`"Missing or invalid API key"`) for both missing and wrong keys, with rate limiting enforced before auth (`app/main.py`). |
| 4 | **2FA simple bypass** (`goal2_lab4_2fa-bypass_solved.png`) | Logged in with valid username/password, skipped the 2FA verification step, and browsed directly to `/my-account`. | Server marked the session authenticated after step 1 instead of enforcing 2FA completion on protected routes. | Use an intermediate `"pending 2FA"` session state, regenerate the session ID only after 2FA passes, enforce server-side deny-by-default checks on all protected endpoints, and limit 2FA attempts. |
| 5 | **Unprotected admin functionality** (`goal2_lab5_unprotected-admin_solved.png`) | Checked `/robots.txt`, found `/administrator-panel`, and accessed it directly without authentication to delete user `carlos`. | Broken Function Level Authorization (OWASP API5) and reliance on security through obscurity (`robots.txt` is public). | Enforce server-side admin role checks (deny by default) on every admin route, keep sensitive paths out of `robots.txt` and client code, isolate admin panels, and log admin actions. |
| 6 | **User ID controlled by request parameter** (`goal2_lab6_idor_solved.png`) | Logged in as `wiener` and changed `/my-account?id=wiener` to `id=carlos`, exposing `carlos`'s account page and API key. | IDOR / Broken Object Level Authorization (OWASP API1): server trusted the client-supplied `id` without checking session ownership. | Derive the current user from the server session (`/my-account` without an `id` parameter), enforce ownership/admin checks (`requested_id == session.user_id`) whenever an ID is required, do not rely on UUIDs alone, and add automated `403` cross-user tests. |

## 2. Pattern Summary & Connection to Threat Model

| Category | Labs | Shared Root Cause | Core Defence |
|---|---|---|---|
| **SQL Injection** | 1, 2 | Concatenating untrusted input into SQL statements | Parameterized queries / prepared statements |
| **Authentication** | 3, 4 | Information leakage in responses; incomplete server-side auth state | Uniform error responses, rate limiting, explicit session states |
| **Access Control** | 5, 6 | Missing server-side function-level and object-level authorisation | Deny by default; verify role and object ownership on every request |

* **Link to `docs/security_threat_model.md`:** OWASP **API1** (BOLA) and **API5** (BFLA) are ranked low in the current threat model because the Document Assistant prototype is single-user and has no admin panel. Labs 5 and 6 demonstrate the exact access-control risks that must be addressed if the system later expands to multi-user corpora or administrative routes.
