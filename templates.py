"""
ETL Configuration Templates
Pre-built templates for common data integration scenarios
"""

# Template 1: Simple Data Copy
TEMPLATE_SIMPLE_COPY = {
    'name': 'Simple Table Copy',
    'description': 'Copy entire table from source to target',
    'icon': 'copy',
    'config': {
        'source_query': None,
        'source_table': '',
        'target_table': '',
        'load_strategy': 'replace',
        'column_mapping': {},
        'filters': [],
        'remove_duplicates': False,
        'data_types': {}
    }
}

# Template 2: Data Migration with Transformations
TEMPLATE_MIGRATION = {
    'name': 'Database Migration',
    'description': 'Migrate data between databases with transformations',
    'icon': 'database',
    'config': {
        'source_table': '',
        'target_table': '',
        'load_strategy': 'replace',
        'column_mapping': {},
        'filters': [
            {'column': 'status', 'operator': 'equals', 'value': 'active'}
        ],
        'remove_duplicates': True,
        'data_types': {},
        'transformations': [
            {'type': 'trim', 'column': 'name'},
            {'type': 'uppercase', 'column': 'status'},
            {'type': 'date_format', 'column': 'created_at', 'format': 'YYYY-MM-DD'}
        ]
    }
}

# Template 3: Data Warehouse Loading
TEMPLATE_DW_LOAD = {
    'name': 'Data Warehouse Load',
    'description': 'Load transactional data into data warehouse',
    'icon': 'warehouse',
    'config': {
        'source_table': '',
        'target_table': 'fact_table',
        'load_strategy': 'append',
        'column_mapping': {
            'transaction_id': 'txn_id',
            'order_date': 'date_key',
            'customer_id': 'cust_key'
        },
        'filters': [
            {'column': 'transaction_date', 'operator': 'greater_than', 'value': 'CURRENT_DATE - INTERVAL 1 DAY'}
        ],
        'remove_duplicates': True,
        'data_types': {
            'date_key': 'DATE',
            'amount': 'DECIMAL(18,2)',
            'cust_key': 'INTEGER'
        }
    }
}

# Template 4: Incremental Data Load
TEMPLATE_INCREMENTAL = {
    'name': 'Incremental Load',
    'description': 'Load only new/changed records (CDC)',
    'icon': 'sync',
    'config': {
        'source_query': 'SELECT * FROM source_table WHERE updated_at > ?',
        'target_table': 'target_table',
        'load_strategy': 'append',
        'column_mapping': {},
        'filters': [
            {'column': 'is_active', 'operator': 'equals', 'value': True}
        ],
        'remove_duplicates': True,
        'merge_key': 'id'
    }
}

# Template 5: Data Consolidation
TEMPLATE_CONSOLIDATION = {
    'name': 'Data Consolidation',
    'description': 'Consolidate data from multiple sources',
    'icon': 'merge',
    'config': {
        'source_tables': ['source1', 'source2', 'source3'],
        'target_table': 'consolidated_table',
        'load_strategy': 'append',
        'column_mapping': {},
        'remove_duplicates': True,
        'join_type': 'UNION',
        'transformations': []
    }
}

# Template 6: Data Archiving
TEMPLATE_ARCHIVE = {
    'name': 'Data Archiving',
    'description': 'Archive old records to archive database',
    'icon': 'archive',
    'config': {
        'source_table': '',
        'target_table': 'archive_table',
        'load_strategy': 'append',
        'filters': [
            {'column': 'created_at', 'operator': 'less_than', 'value': 'CURRENT_DATE - INTERVAL 1 YEAR'}
        ],
        'remove_duplicates': False,
        'archive_source_after': True
    }
}

# Template 7: Data Quality Check
TEMPLATE_DATA_QUALITY = {
    'name': 'Data Quality Check',
    'description': 'Validate and clean data during load',
    'icon': 'check',
    'config': {
        'source_table': '',
        'target_table': 'validated_data',
        'load_strategy': 'append',
        'validations': [
            {'column': 'email', 'type': 'regex', 'pattern': '^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\\.[a-zA-Z]{2,}$'},
            {'column': 'phone', 'type': 'length', 'min': 10, 'max': 15},
            {'column': 'age', 'type': 'range', 'min': 0, 'max': 150},
            {'column': 'status', 'type': 'in_list', 'values': ['active', 'inactive', 'pending']}
        ],
        'error_handling': 'quarantine',  # skip, fail, quarantine
        'error_table': 'data_errors'
    }
}

# Template 8: Real-time Sync
TEMPLATE_REALTIME_SYNC = {
    'name': 'Real-time Sync',
    'description': 'Synchronize data in near real-time',
    'icon': 'bolt',
    'config': {
        'source_table': '',
        'target_table': '',
        'load_strategy': 'upsert',
        'merge_key': 'id',
        'sync_interval': 300,  # 5 minutes
        'change_detection': 'timestamp',  # timestamp, checksum, cdc
        'timestamp_column': 'updated_at'
    }
}

# Template 9: API Data Load
TEMPLATE_API_LOAD = {
    'name': 'API Data Load',
    'description': 'Load data from REST API',
    'icon': 'globe',
    'config': {
        'source_type': 'api',
        'api_url': 'https://api.example.com/data',
        'api_method': 'GET',
        'api_auth': 'bearer_token',
        'api_headers': {'Accept': 'application/json'},
        'target_table': '',
        'load_strategy': 'append',
        'pagination': {'type': 'offset', 'limit': 100},
        'flatten_json': True
    }
}

# Template 10: File Import (CSV/Excel)
TEMPLATE_FILE_IMPORT = {
    'name': 'File Import',
    'description': 'Import data from CSV or Excel files',
    'icon': 'file',
    'config': {
        'source_type': 'file',
        'file_path': '',
        'file_type': 'csv',  # csv, excel, json, parquet
        'delimiter': ',',
        'encoding': 'utf-8',
        'skip_rows': 0,
        'target_table': '',
        'load_strategy': 'append',
        'column_mapping': {},
        'transformations': []
    }
}

# Common Transformations
TRANSFORMATIONS = {
    'trim': {'description': 'Trim whitespace', 'requires': ['column']},
    'uppercase': {'description': 'Convert to uppercase', 'requires': ['column']},
    'lowercase': {'description': 'Convert to lowercase', 'requires': ['column']},
    'replace': {'description': 'Replace values', 'requires': ['column', 'old', 'new']},
    'substring': {'description': 'Extract substring', 'requires': ['column', 'start', 'length']},
    'concatenate': {'description': 'Combine columns', 'requires': ['columns', 'separator']},
    'date_format': {'description': 'Format date', 'requires': ['column', 'format']},
    'round': {'description': 'Round number', 'requires': ['column', 'decimals']},
    'hash': {'description': 'Hash value', 'requires': ['column', 'algorithm']},
    'split': {'description': 'Split into multiple columns', 'requires': ['column', 'delimiter']},
}

# Export all templates
TEMPLATES = {
    'simple_copy': TEMPLATE_SIMPLE_COPY,
    'migration': TEMPLATE_MIGRATION,
    'dw_load': TEMPLATE_DW_LOAD,
    'incremental': TEMPLATE_INCREMENTAL,
    'consolidation': TEMPLATE_CONSOLIDATION,
    'archive': TEMPLATE_ARCHIVE,
    'data_quality': TEMPLATE_DATA_QUALITY,
    'realtime_sync': TEMPLATE_REALTIME_SYNC,
    'api_load': TEMPLATE_API_LOAD,
    'file_import': TEMPLATE_FILE_IMPORT,
}

def get_template(template_id):
    """Get a template by ID"""
    return TEMPLATES.get(template_id)

def list_templates():
    """List all available templates"""
    return [
        {
            'id': key,
            'name': value['name'],
            'description': value['description'],
            'icon': value['icon']
        }
        for key, value in TEMPLATES.items()
    ]

def apply_template(template_id, overrides=None):
    """Apply a template with optional overrides"""
    template = get_template(template_id)
    if not template:
        raise ValueError(f"Template {template_id} not found")
    
    config = template['config'].copy()
    if overrides:
        config.update(overrides)
    
    return config
