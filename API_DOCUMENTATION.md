# AOS Data Studio - Complete API Documentation

## Base URL
```
http://localhost:5000/api
https://your-domain.com/api (Production)
```

## Authentication
All endpoints (except `/auth/register` and `/auth/login`) require authentication via session cookies.

## Response Format
All responses are in JSON format:
```json
{
  "data": {...},
  "message": "Success message",
  "error": "Error message if applicable"
}
```

## Authentication Endpoints

### Register User
```http
POST /auth/register
Content-Type: application/json

{
  "username": "john_doe",
  "email": "john@example.com",
  "password": "secure_password"
}
```

**Response (201)**
```json
{
  "message": "User registered successfully",
  "user_id": 1
}
```

### Login
```http
POST /auth/login
Content-Type: application/json

{
  "username": "john_doe",
  "password": "secure_password"
}
```

**Response (200)**
```json
{
  "message": "Logged in successfully",
  "user_id": 1
}
```

### Logout
```http
POST /auth/logout
```

**Response (200)**
```json
{
  "message": "Logged out successfully"
}
```

---

## Database Connections

### List All Connections
```http
GET /connections
Authorization: Cookie
```

**Response (200)**
```json
[
  {
    "id": "conn_uuid_1",
    "name": "Production PostgreSQL",
    "db_type": "postgres",
    "host": "db.example.com",
    "port": 5432,
    "database": "production",
    "schema": "public",
    "ssl_enabled": true,
    "created_at": "2024-01-15T10:30:00Z"
  }
]
```

### Create Connection
```http
POST /connections
Content-Type: application/json

{
  "name": "Production Database",
  "db_type": "postgres",
  "host": "db.example.com",
  "port": 5432,
  "database": "production_db",
  "username": "db_user",
  "password": "db_password",
  "schema": "public",
  "ssl_enabled": true
}
```

**Response (201)**
```json
{
  "id": "conn_uuid_1",
  "name": "Production Database",
  "db_type": "postgres",
  "host": "db.example.com",
  "port": 5432,
  "database": "production_db",
  "schema": "public",
  "ssl_enabled": true,
  "created_at": "2024-01-15T10:30:00Z"
}
```

### Get Connection Details
```http
GET /connections/{connection_id}
```

**Response (200)** - Same as create response

### Update Connection
```http
PUT /connections/{connection_id}
Content-Type: application/json

{
  "name": "Updated Name",
  "host": "new-host.example.com"
}
```

### Test Connection
```http
POST /connections/{connection_id}/test
```

**Response (200)**
```json
{
  "message": "Connection successful"
}
```

### Get Schemas (PostgreSQL)
```http
GET /connections/{connection_id}/schemas
```

**Response (200)**
```json
{
  "schemas": ["public", "analytics", "staging"]
}
```

### Get Tables
```http
GET /connections/{connection_id}/tables?schema=public
```

**Response (200)**
```json
{
  "tables": ["users", "orders", "products", "transactions"]
}
```

### Delete Connection
```http
DELETE /connections/{connection_id}
```

**Response (200)**
```json
{
  "message": "Connection deleted"
}
```

---

## Projects

### List All Projects
```http
GET /projects
```

**Response (200)**
```json
[
  {
    "id": "proj_uuid_1",
    "name": "Sales Data ETL",
    "description": "ETL for sales department",
    "version": "1.0.0",
    "status": "active",
    "job_count": 5,
    "created_at": "2024-01-15T10:30:00Z",
    "updated_at": "2024-01-15T10:30:00Z"
  }
]
```

### Create Project
```http
POST /projects
Content-Type: application/json

{
  "name": "Sales Data ETL",
  "description": "ETL for sales department"
}
```

**Response (201)**
```json
{
  "id": "proj_uuid_1",
  "name": "Sales Data ETL",
  "description": "ETL for sales department",
  "version": "1.0.0",
  "status": "active",
  "job_count": 0,
  "created_at": "2024-01-15T10:30:00Z",
  "updated_at": "2024-01-15T10:30:00Z"
}
```

### Get Project Details
```http
GET /projects/{project_id}
```

**Response (200)**
```json
{
  "id": "proj_uuid_1",
  "name": "Sales Data ETL",
  "description": "ETL for sales department",
  "version": "1.0.0",
  "status": "active",
  "created_at": "2024-01-15T10:30:00Z",
  "updated_at": "2024-01-15T10:30:00Z",
  "jobs": [
    {
      "id": "job_uuid_1",
      "project_id": "proj_uuid_1",
      "name": "Daily Sales Load",
      "status": "ready",
      "created_at": "2024-01-15T10:30:00Z"
    }
  ]
}
```

### Update Project
```http
PUT /projects/{project_id}
Content-Type: application/json

{
  "name": "Updated Project Name",
  "version": "2.0.0",
  "status": "archived"
}
```

### Delete Project
```http
DELETE /projects/{project_id}
```

---

## Jobs

### List Jobs in Project
```http
GET /projects/{project_id}/jobs
```

**Response (200)**
```json
[
  {
    "id": "job_uuid_1",
    "project_id": "proj_uuid_1",
    "name": "Daily Sales Load",
    "description": "Load daily sales data",
    "job_type": "etl",
    "status": "ready",
    "source_connection_id": "conn_uuid_1",
    "target_connection_id": "conn_uuid_2",
    "created_at": "2024-01-15T10:30:00Z",
    "updated_at": "2024-01-15T10:30:00Z"
  }
]
```

### Create Job
```http
POST /projects/{project_id}/jobs
Content-Type: application/json

{
  "name": "Daily Sales Load",
  "description": "Load daily sales data",
  "job_type": "etl",
  "source_connection_id": "conn_uuid_1",
  "target_connection_id": "conn_uuid_2",
  "config": {
    "source_table": "orders",
    "target_table": "dw_orders",
    "load_strategy": "append",
    "column_mapping": {
      "order_id": "order_no",
      "order_date": "date"
    },
    "filters": [
      {
        "column": "status",
        "operator": "equals",
        "value": "completed"
      }
    ],
    "remove_duplicates": true
  }
}
```

### Get Job Details
```http
GET /jobs/{job_id}
```

### Update Job
```http
PUT /jobs/{job_id}
Content-Type: application/json

{
  "name": "Updated Job Name",
  "config": {
    "source_table": "new_table"
  }
}
```

### Execute Job
```http
POST /jobs/{job_id}/execute
```

**Response (202)**
```json
{
  "log_id": "log_uuid_1",
  "status": "RUNNING",
  "message": "Job execution started"
}
```

### Stop Job
```http
POST /jobs/{job_id}/stop
```

### Get Job Logs
```http
GET /jobs/{job_id}/logs?page=1&per_page=20&status=SUCCESS
```

**Response (200)**
```json
{
  "total": 100,
  "pages": 5,
  "current_page": 1,
  "logs": [
    {
      "id": "log_uuid_1",
      "job_id": "job_uuid_1",
      "status": "SUCCESS",
      "message": "Job completed",
      "rows_processed": 5000,
      "duration_seconds": 45.32,
      "started_at": "2024-01-15T10:30:00Z",
      "completed_at": "2024-01-15T10:31:00Z"
    }
  ]
}
```

### Preview Job Data
```http
POST /jobs/{job_id}/data-preview
Content-Type: application/json

{
  "limit": 100
}
```

**Response (200)**
```json
{
  "data": [
    {"order_id": 1, "customer": "John", "amount": 100.00},
    {"order_id": 2, "customer": "Jane", "amount": 150.00}
  ],
  "columns": ["order_id", "customer", "amount"],
  "row_count": 2,
  "total_columns": 3
}
```

### Schedule Job
```http
POST /jobs/{job_id}/schedule
Content-Type: application/json

{
  "enabled": true,
  "frequency": "daily",
  "time": "02:00",
  "timezone": "UTC",
  "days": []
}
```

### Validate Job Configuration
```http
POST /jobs/{job_id}/validate
```

**Response (200)**
```json
{
  "valid": true,
  "errors": [],
  "warnings": ["Large number of filters may impact performance"]
}
```

### Export Job Logs
```http
GET /jobs/{job_id}/export-logs
```

**Response** - CSV file download

### Delete Job
```http
DELETE /jobs/{job_id}
```

---

## Statistics & Monitoring

### Get Job Statistics
```http
GET /jobs/statistics
```

**Response (200)**
```json
{
  "total_jobs": 25,
  "successful_executions": 480,
  "failed_executions": 12,
  "average_duration": 52.34,
  "last_7_days": {
    "executions": 42,
    "success_rate": 97.6
  }
}
```

---

## Error Responses

### 400 Bad Request
```json
{
  "error": "Invalid request data"
}
```

### 401 Unauthorized
```json
{
  "error": "Not authenticated"
}
```

### 403 Forbidden
```json
{
  "error": "Access denied"
}
```

### 404 Not Found
```json
{
  "error": "Resource not found"
}
```

### 500 Server Error
```json
{
  "error": "Internal server error"
}
```

---

## Rate Limiting

- **General endpoints**: 10 requests/second
- **API endpoints**: 100 requests/second
- **Health check**: Unlimited

---

## Pagination

List endpoints support pagination:
```
GET /resource?page=1&per_page=20
```

Query Parameters:
- `page` (default: 1) - Page number
- `per_page` (default: 20) - Items per page

Response includes:
- `total` - Total number of items
- `pages` - Total number of pages
- `current_page` - Current page number

---

## Data Types

### Database Types
- `postgres` - PostgreSQL
- `mysql` - MySQL
- `oracle` - Oracle Database
- `sqlserver` - SQL Server
- `mongodb` - MongoDB

### Load Strategies
- `replace` - Replace entire table
- `append` - Append to existing data
- `upsert` - Update or insert

### Job Status
- `draft` - Not yet ready
- `ready` - Ready to execute
- `running` - Currently executing
- `completed` - Execution finished
- `failed` - Execution failed

### Log Status
- `RUNNING` - Job running
- `SUCCESS` - Job succeeded
- `FAILED` - Job failed
- `STOPPED` - Job stopped by user

---

## Code Examples

### Python (requests)
```python
import requests

BASE_URL = "http://localhost:5000/api"
session = requests.Session()

# Login
session.post(f"{BASE_URL}/auth/login", json={
    "username": "john_doe",
    "password": "password"
})

# Create connection
conn = session.post(f"{BASE_URL}/connections", json={
    "name": "Production DB",
    "db_type": "postgres",
    "host": "localhost",
    "port": 5432,
    "database": "proddb",
    "username": "user",
    "password": "pass"
})

# Execute job
job_exec = session.post(f"{BASE_URL}/jobs/job_id/execute")
```

### JavaScript (fetch)
```javascript
const BASE_URL = "http://localhost:5000/api";

// Login
fetch(`${BASE_URL}/auth/login`, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({
    username: 'john_doe',
    password: 'password'
  }),
  credentials: 'include'
})

// Execute job
fetch(`${BASE_URL}/jobs/job_id/execute`, {
  method: 'POST',
  credentials: 'include'
})
```

---

## Support

For API issues or questions:
- Email: api-support@aos-data-studio.com
- Documentation: https://docs.aos-data-studio.com
