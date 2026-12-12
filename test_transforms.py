"""Tests for the Talend style transformation components (etl_expr.py / etl_transforms.py)."""
from decimal import Decimal

import pandas as pd
import pytest

import etl_expr
import etl_transforms as T


class Ctx(T.PipelineContext):
    def __init__(self, **kw):
        self.logs, self.rejects = [], []
        super().__init__(log=lambda m, l='INFO': self.logs.append((l, m)),
                         reject=lambda df, kind: (self.rejects.append((kind, df.copy())), f'/tmp/{kind}.csv')[1], **kw)


def run(df, component, settings, ctx=None, name=None):
    ctx = ctx or Ctx()
    return T.run_pipeline(df, [{'component': component, 'name': name or component, 'settings': settings}], ctx, quiet=True)


@pytest.fixture
def df():
    return pd.DataFrame({
        'ID': [1, 2, 3, 4, 5],
        'NAME': ['  ali ', 'Sara', None, 'omar', 'Ali'],
        'DEPT': ['A', 'B', 'A', 'B', 'A'],
        'SALARY': [100.0, 200.5, None, 50.0, 300.0],
        'DT': ['2024-01-05', '2024-02-10', 'bad', '2024-03-15', None],
    })


def ev(text, **row):
    e = etl_expr.Expression(text)
    env = etl_expr.Env(etl_expr.build_cmap(row.keys()))
    env.row = row
    return e.eval(env)


# ---------------------------------------------------------------- expressions
def test_expr_basics():
    assert ev('row1.a * row1.b + 1', A=3, B=2.5) == 8.5
    assert ev('a > 1 && b == "x" || !c', A=0, B='x', C=False) is True
    assert ev('c ? "y" : "n"', C=True) == 'y'
    assert ev('"id-" + id', ID=7) == 'id-7'
    assert ev('"v=" + v', V=None) == 'v=null'                   # Java semantic
    assert ev('row1["My Col"] + 1', **{'My Col': 1}) == 2


def test_expr_routines():
    assert ev('StringHandling.UPCASE(StringHandling.TRIM(n))', N='  ab ') == 'AB'
    assert ev('StringHandling.LEFT(n, 2)', N='abcd') == 'ab'
    assert ev('n.trim().toLowerCase().equals("ab")', N=' AB ') is True
    assert ev('TalendDate.formatDate("yyyy-MM-dd", TalendDate.parseDate("dd/MM/yyyy", d))', D='05/03/2024') == '2024-03-05'
    assert ev('TalendDate.diffDate(TalendDate.parseDate("yyyy-MM-dd","2024-03-10"), TalendDate.parseDate("yyyy-MM-dd","2024-03-01"), "dd")') == 9
    assert ev('NVL(x, 5)', X=None) == 5
    assert ev('Relational.ISNULL(x)', X=None) is True
    assert ev('Mathematical.ABS(x)', X=-3) == 3
    assert ev('Integer.parseInt(x) + 1', X='41') == 42


def test_expr_errors():
    with pytest.raises(etl_expr.ExprSyntaxError):
        etl_expr.Expression('1 +')
    with pytest.raises(etl_expr.ExprSyntaxError):
        etl_expr.Expression('Nope.call(1)') if False else etl_expr.Expression('foo(1)')
    with pytest.raises(etl_expr.ExprError, match='NullPointer'):
        ev('x.trim()', X=None)
    with pytest.raises(etl_expr.ExprError, match='Division by zero'):
        ev('1 / x', X=0)


# ---------------------------------------------------------------- tFilterRow
def test_filter_row_and_or(df):
    out = run(df, 'tfilterrow', {'logic': 'AND', 'conditions': [
        {'column': 'dept', 'operator': 'equals', 'value': 'A'},
        {'column': 'SALARY', 'operator': 'gt', 'value': '100'}]})
    assert out['ID'].tolist() == [5]
    out = run(df, 'tfilterrow', {'logic': 'OR', 'conditions': [
        {'column': 'ID', 'operator': 'lt', 'value': 2}, {'column': 'ID', 'operator': 'gte', 'value': 5}]})
    assert out['ID'].tolist() == [1, 5]


def test_filter_row_operators(df):
    f = lambda **c: run(df, 'tfilterrow', {'conditions': [c]})['ID'].tolist()
    assert f(column='NAME', operator='is_null') == [3]
    assert f(column='NAME', operator='not_null') == [1, 2, 4, 5]
    assert f(column='NAME', operator='contains', value='ar') == [2, 4]
    assert f(column='NAME', operator='equals_ignore_case', value='ALI') == [5]
    assert f(column='NAME', operator='starts_with', value='om') == [4]
    assert f(column='DEPT', operator='in', value='B, C') == [2, 4]
    assert f(column='DEPT', operator='not_in', value='B') == [1, 3, 5]
    assert f(column='ID', operator='between', value=2, value2=4) == [2, 3, 4]
    assert f(column='NAME', operator='regex', value='^S') == [2]
    assert f(column='NAME', operator='is_empty') == [3]
    assert f(column='SALARY', operator='not_equals', value=100) == [2, 3, 4, 5]   # NULL <> 100 is kept, like Java


def test_filter_row_object_numbers():
    d = pd.DataFrame({'X': [Decimal('1'), Decimal('10'), Decimal('2')]})
    assert run(d, 'tfilterrow', {'conditions': [{'column': 'X', 'operator': 'gt', 'value': '1.5'}]})['X'].tolist() == [Decimal('10'), Decimal('2')]


def test_filter_row_advanced_and_reject(df):
    ctx = Ctx()
    out = run(df, 'tfilterrow', {'expression': 'row1.dept == "A" && !Relational.ISNULL(row1.salary)', 'write_rejects': True}, ctx)
    assert out['ID'].tolist() == [1, 5]
    assert ctx.rejects and len(ctx.rejects[0][1]) == 3


def test_filter_row_unknown_column(df):
    with pytest.raises(T.TransformError, match='not found'):
        run(df, 'tfilterrow', {'conditions': [{'column': 'zzz', 'operator': 'equals', 'value': 1}]})


# ---------------------------------------------------------------- tSortRow
def test_sort_multi(df):
    out = run(df, 'tsortrow', {'keys': [{'column': 'DEPT', 'order': 'asc'}, {'column': 'SALARY', 'order': 'desc', 'type': 'num'}]})
    assert out['ID'].tolist() == [5, 1, 3, 2, 4]
    assert list(out.columns) == list(df.columns)


# ---------------------------------------------------------------- tAggregateRow
def test_aggregate(df):
    out = run(df, 'taggregaterow', {'group_by': 'DEPT', 'operations': [
        {'column': 'SALARY', 'function': 'sum', 'output': 'TOTAL'},
        {'column': 'SALARY', 'function': 'avg'},
        {'column': 'ID', 'function': 'count', 'output': 'N'},
        {'column': 'NAME', 'function': 'list', 'output': 'NAMES', 'delimiter': '|'},
        {'column': 'ID', 'function': 'max'},
    ]})
    a = out.set_index('DEPT')
    assert a.loc['A', 'TOTAL'] == 400.0 and a.loc['A', 'N'] == 3
    assert a.loc['B', 'SALARY_avg'] == pytest.approx(125.25)
    assert a.loc['A', 'NAMES'] == '  ali |Ali'
    assert a.loc['B', 'ID_max'] == 4


def test_aggregate_no_group_and_count_star(df):
    out = run(df, 'taggregaterow', {'operations': [{'column': '*', 'function': 'count', 'output': 'ROWS'},
                                                   {'column': 'DEPT', 'function': 'count_distinct', 'output': 'D'}]})
    assert out.to_dict('records') == [{'ROWS': 5, 'D': 2}]


def test_aggregate_group_only(df):
    out = run(df, 'taggregaterow', {'group_by': ['DEPT']})
    assert sorted(out['DEPT'].tolist()) == ['A', 'B']


def test_aggregate_non_numeric_sum(df):
    with pytest.raises(T.TransformError, match='numeric'):
        run(df, 'taggregaterow', {'group_by': 'DEPT', 'operations': [{'column': 'NAME', 'function': 'sum'}]})


# ---------------------------------------------------------------- tReplace
def test_replace_modes(df):
    out = run(df, 'treplace', {'rules': [
        {'column': 'NAME', 'mode': 'substring', 'search': 'a', 'replace': '@', 'case_sensitive': False},
        {'column': 'DEPT', 'mode': 'exact', 'search': 'B', 'replace': 'BB'},
        {'column': 'NAME', 'mode': 'regex', 'search': r'^(\S+)$', 'replace': '<$1>'},
    ]})
    assert out['DEPT'].tolist() == ['A', 'BB', 'A', 'BB', 'A']
    assert out['NAME'].tolist()[1] == '<S@r@>' and out['NAME'].tolist()[2] is None


def test_replace_null_and_to_null(df):
    out = run(df, 'treplace', {'rules': [{'column': 'NAME', 'mode': 'null', 'replace': 'N/A'},
                                         {'column': 'DEPT', 'mode': 'exact', 'search': 'B', 'replace_with_null': True}]})
    assert out['NAME'].tolist()[2] == 'N/A'
    assert out['DEPT'].isna().sum() == 2


# ---------------------------------------------------------------- tConvertType
def test_convert_types(df):
    out = run(df, 'tconverttype', {'conversions': [
        {'column': 'SALARY', 'type': 'int'},
        {'column': 'DT', 'type': 'date', 'format': 'yyyy-MM-dd', 'on_error': 'null'},
        {'column': 'ID', 'type': 'string'}]})
    assert out['SALARY'].tolist()[0] == 100 and pd.isna(out['SALARY'].tolist()[2])
    assert out['DT'].isna().tolist() == [False, False, True, False, True]
    assert out['ID'].tolist() == ['1', '2', '3', '4', '5']


def test_convert_fail_and_reject(df):
    with pytest.raises(T.TransformError, match='cannot be converted'):
        run(df, 'tconverttype', {'conversions': [{'column': 'DT', 'type': 'date', 'format': 'yyyy-MM-dd'}]})
    ctx = Ctx()
    out = run(df, 'tconverttype', {'conversions': [{'column': 'DT', 'type': 'date', 'format': 'yyyy-MM-dd', 'on_error': 'reject'}]}, ctx)
    assert out['ID'].tolist() == [1, 2, 4, 5] and ctx.rejects[0][1]['ID'].tolist() == [3]


def test_convert_bool_decimal():
    d = pd.DataFrame({'B': ['yes', 'N', '1'], 'D': ['1.50', '2', '3.1']})
    out = run(d, 'tconverttype', {'conversions': [{'column': 'B', 'type': 'bool'}, {'column': 'D', 'type': 'decimal'}]})
    assert out['B'].tolist() == [True, False, True] and out['D'].tolist()[0] == Decimal('1.50')


# ---------------------------------------------------------------- tFilterColumns
def test_filter_columns(df):
    assert list(run(df, 'tfiltercolumns', {'columns': 'name, ID'}).columns) == ['NAME', 'ID']
    assert 'DT' not in run(df, 'tfiltercolumns', {'mode': 'drop', 'columns': ['DT']}).columns


# ---------------------------------------------------------------- tMapExpr
def test_map_expr(df):
    out = run(df, 'tmapexpr', {
        'variables': [{'name': 'bonus', 'expression': 'NVL(row1.salary, 0) * 0.1'}],
        'outputs': [
            {'name': 'NAME_UP', 'expression': 'Relational.ISNULL(row1.name) ? "?" : StringHandling.UPCASE(row1.name.trim())'},
            {'name': 'TOTAL', 'expression': 'NVL(row1.salary, 0) + Var.bonus', 'type': 'double'},
            {'name': 'SEQ', 'expression': 'Numeric.sequence("s", 1, 1)', 'type': 'int'}],
        'filter': 'row1.dept == "A"'})
    assert out['ID'].tolist() == [1, 3, 5]
    assert out['NAME_UP'].tolist() == ['ALI', '?', 'ALI']
    assert out['TOTAL'].tolist() == pytest.approx([110.0, 0.0, 330.0])
    assert out['SEQ'].tolist() == [1, 2, 3]


def test_map_expr_replace_and_drop_input(df):
    out = run(df, 'tmapexpr', {'keep_input': False, 'outputs': [{'name': 'id', 'expression': 'row1.id * 10'}]})
    assert list(out.columns) == ['id'] and out['id'].tolist() == [10, 20, 30, 40, 50]
    out = run(df, 'tmapexpr', {'outputs': [{'name': 'id', 'expression': 'row1.id * 10'}]})
    assert list(out.columns).count('ID') == 1 and 'id' not in out.columns        # replaced in place (case-insensitive)


def test_map_expr_errors(df):
    with pytest.raises(T.TransformError, match='NullPointer'):
        run(df, 'tmapexpr', {'outputs': [{'name': 'x', 'expression': 'row1.name.trim()'}]})
    out = run(df, 'tmapexpr', {'on_error': 'null', 'outputs': [{'name': 'x', 'expression': 'row1.name.trim()'}]})
    assert out['x'].isna().sum() == 1
    with pytest.raises(T.TransformError, match='not found'):
        run(df, 'tmapexpr', {'outputs': [{'name': 'x', 'expression': 'row1.nope + 1'}]})


# ---------------------------------------------------------------- validation / pipeline
def test_validate_pipeline():
    ok = [{'component': 'tsortrow', 'settings': {'keys': [{'column': 'A'}]}}]
    assert T.validate_pipeline(ok) is None
    assert 'sort key' in T.validate_pipeline([{'component': 'tsortrow', 'name': 's', 'settings': {}}])
    assert 'expression' in T.validate_pipeline([{'component': 'tmapexpr', 'settings': {'outputs': [{'name': 'a', 'expression': '1 +'}]}}]).lower()
    assert 'operator' in T.validate_pipeline([{'component': 'tfilterrow', 'settings': {'conditions': [{'column': 'a', 'operator': 'zzz', 'value': 1}]}}])
    assert T.validate_pipeline([{'component': 'tsortrow', 'enabled': False, 'settings': {}}]) is None
    assert T.validate_pipeline([{'component': 'tsortrow', 'settings': '{"keys": [{"column": "A"}]}'}]) is None


def test_can_stream():
    assert T.can_stream([{'component': 'tfilterrow'}, {'component': 'tmapexpr'}])
    assert not T.can_stream([{'component': 'tfilterrow'}, {'component': 'taggregaterow'}])


def test_pipeline_chain(df):
    ctx = Ctx()
    out = T.run_pipeline(df, [
        {'component': 'tfilterrow', 'settings': {'conditions': [{'column': 'DEPT', 'operator': 'equals', 'value': 'A'}]}},
        {'component': 'taggregaterow', 'settings': {'group_by': 'DEPT', 'operations': [{'column': 'ID', 'function': 'count', 'output': 'N'}]}},
    ], ctx)
    assert out.to_dict('records') == [{'DEPT': 'A', 'N': 3}]
    assert any('tFilterRow' in m and '5 -> 3' in m for _, m in ctx.logs)


def test_map_expr_output_inherits_job_default_on_error(df):
    out = run(df, 'tmapexpr', {'on_error': 'null', 'outputs': [{'name': 'x', 'expression': 'row1.name.trim()', 'on_error': ''}]})
    assert out['x'].isna().sum() == 1


def test_job_log_is_appended_per_day(tmp_path):
    import os
    import etl_features
    cfg = {'file_log': {'enabled': True, 'mode': 'always', 'dir': str(tmp_path)}}
    p1 = etl_features.write_job_log_file('My Job', '1', 'FAILED', 0, 'a', 'b', ['[x] [ERROR] boom'], [], cfg, log_id=1)
    p2 = etl_features.write_job_log_file('My Job', '1', 'SUCCESS', 5, 'c', 'd', ['[x] [INFO] ok'], [], cfg, log_id=2)
    assert p1 == p2 and len(os.listdir(tmp_path)) == 1
    text = open(p1, encoding='utf-8').read()
    assert text.index('FAILED') < text.index('SUCCESS') and text.count('Job      : My Job') == 2


# ================================================================ batch 2
def test_normalize():
    d = pd.DataFrame({'ID': [1, 2, 3, 4], 'TAGS': ['a, b,,c', 'x', None, '']})
    out = run(d, 'tnormalize', {'column': 'TAGS', 'separator': ','})
    assert out['ID'].tolist() == [1, 1, 1, 2, 3, 4]
    assert out['TAGS'].tolist()[:4] == ['a', 'b', 'c', 'x'] and out['TAGS'].isna().tolist()[4:] == [True, True]
    out = run(d, 'tnormalize', {'column': 'TAGS', 'separator': ',', 'keep_rows_without_value': False})
    assert out['ID'].tolist() == [1, 1, 1, 2]
    out = run(pd.DataFrame({'A': ['1;2|3']}), 'tnormalize', {'column': 'A', 'separator': '[;|]', 'regex': True})
    assert out['A'].tolist() == ['1', '2', '3']


def test_denormalize():
    d = pd.DataFrame({'DEPT': ['A', 'B', 'A', 'A'], 'NAME': ['x', 'y', 'z', 'x'], 'N': [1, 2, 3, 4]})
    out = run(d, 'tdenormalize', {'group_by': 'DEPT', 'columns': [{'column': 'NAME', 'delimiter': '|', 'distinct': True}]}).set_index('DEPT')
    assert out.loc['A', 'NAME'] == 'x|z' and out.loc['B', 'NAME'] == 'y' and out.loc['A', 'N'] == 1


def test_pivot_and_unpivot():
    d = pd.DataFrame({'ID': [1, 1, 2], 'MONTH': ['JAN', 'FEB', 'JAN'], 'AMT': [10, 20, 5]})
    out = run(d, 'tpivot', {'group_by': 'ID', 'pivot_column': 'MONTH', 'value_column': 'AMT', 'function': 'sum', 'fill_value': 0, 'prefix': 'M_'})
    assert list(out.columns) == ['ID', 'M_JAN', 'M_FEB'] or sorted(out.columns) == ['ID', 'M_FEB', 'M_JAN']
    r = out.set_index('ID')
    assert r.loc[1, 'M_FEB'] == 20 and r.loc[2, 'M_FEB'] == 0 and r.loc[2, 'M_JAN'] == 5
    back = run(out, 'tunpivot', {'id_columns': 'ID', 'value_columns': '*', 'key_name': 'MONTH', 'value_name': 'AMT'})
    assert len(back) == 4 and back['ID'].tolist() == [1, 1, 2, 2]


def test_unpivot_drop_nulls():
    d = pd.DataFrame({'ID': [1, 2], 'A': [1, None], 'B': [None, 2]})
    out = run(d, 'tunpivot', {'id_columns': ['ID'], 'value_columns': 'A, B', 'drop_nulls': True})
    assert out[['ID', 'KEY']].values.tolist() == [[1, 'A'], [2, 'B']]


def test_split_row(df):
    out = run(df.head(2), 'tsplitrow', {'rows': [
        {'outputs': [{'name': 'ID', 'expression': 'row1.id'}, {'name': 'KIND', 'expression': '"NAME"'}, {'name': 'VAL', 'expression': 'row1.name.trim()'}]},
        {'condition': 'row1.dept == "B"', 'outputs': [{'name': 'ID', 'expression': 'row1.id'}, {'name': 'KIND', 'expression': '"DEPT"'}, {'name': 'VAL', 'expression': 'row1.dept'}]}]})
    assert out[['ID', 'KIND', 'VAL']].values.tolist() == [[1, 'NAME', 'ali'], [2, 'NAME', 'Sara'], [2, 'DEPT', 'B']]


def test_sample_row(df):
    assert run(df, 'tsamplerow', {'mode': 'range', 'range': '1, 3..4'})['ID'].tolist() == [1, 3, 4]
    assert run(df, 'tsamplerow', {'mode': 'range', 'range': '4..'})['ID'].tolist() == [4, 5]
    assert run(df, 'tsamplerow', {'mode': 'first', 'count': 2})['ID'].tolist() == [1, 2]
    assert run(df, 'tsamplerow', {'mode': 'last', 'count': 1})['ID'].tolist() == [5]
    assert len(run(df, 'tsamplerow', {'mode': 'random', 'count': 3, 'seed': 1})) == 3
    assert len(run(df, 'tsamplerow', {'mode': 'percent', 'count': 40, 'seed': 1})) == 2
    with pytest.raises(T.TransformError):
        run(df, 'tsamplerow', {'mode': 'range', 'range': 'abc'})


def _unite_ctx(frames):
    ctx = Ctx()
    ctx.fetch_input = lambda i: frames[i].copy()
    return ctx


def test_unite_and_flow_merge():
    a = pd.DataFrame({'ID': [1, 2], 'NAME': ['x', 'y']})
    b = pd.DataFrame({'id': [3], 'name': ['z']})
    c = pd.DataFrame({'ID': [4], 'EXTRA': ['e']})
    comp = lambda kind, ins, st: [{'component': kind, 'name': kind, 'inputs': ins, 'settings': st}]
    ctx = _unite_ctx({'b': b, 'c': c})
    out = T.run_pipeline(a, comp('tunite', ['b'], {'flow_column': 'SRC'}), ctx, quiet=True)
    assert out['ID'].tolist() == [1, 2, 3] and out['SRC'].tolist() == [1, 1, 2] and list(out.columns) == ['ID', 'NAME', 'SRC']
    with pytest.raises(T.TransformError, match='different columns'):
        T.run_pipeline(a, comp('tunite', ['c'], {}), ctx, quiet=True)
    out = T.run_pipeline(a, comp('tflowmerge', ['b', 'c'], {}), ctx, quiet=True)
    assert out['ID'].tolist() == [1, 2, 3, 4] and out['EXTRA'].tolist()[-1] == 'e' and out['NAME'].isna().sum() == 1
    out = T.run_pipeline(a, comp('tunite', ['b'], {'remove_duplicates': True}), _unite_ctx({'b': a}), quiet=True)
    assert len(out) == 2


def test_validate_batch2():
    assert 'connect' in T.validate_pipeline([{'component': 'tunite', 'name': 'u', 'settings': {}}])
    assert T.validate_pipeline([{'component': 'tunite', 'inputs': ['s2'], 'settings': {}}]) is None
    assert 'column' in T.validate_pipeline([{'component': 'tnormalize', 'settings': {}}])
    assert 'rows to keep' in T.validate_pipeline([{'component': 'tsamplerow', 'settings': {'mode': 'range', 'range': ''}}])
    assert not T.can_stream([{'component': 'tunite'}]) and T.can_stream([{'component': 'tnormalize'}])


# ================================================================ batch 3
def test_extract_regex():
    d = pd.DataFrame({'ID': [1, 2, 3, 4], 'REF': ['INV-2024-001', 'INV-2023-17', 'bad', None]})
    out = run(d, 'textractregex', {'column': 'REF', 'regex': r'INV-(\d{4})-(\d+)', 'outputs': [{'name': 'YEAR', 'type': 'int'}, {'name': 'SEQ'}]})
    assert out['YEAR'].tolist()[:2] == [2024, 2023] and pd.isna(out['YEAR'].tolist()[2]) and out['SEQ'].tolist()[:2] == ['001', '17']
    out = run(d, 'textractregex', {'column': 'REF', 'regex': r'INV-(?<y>\d{4})', 'on_nomatch': 'reject', 'keep_source': False})
    assert out['ID'].tolist() == [1, 2, 4] and 'REF' not in out.columns and out['y'].tolist()[:2] == ['2024', '2023']
    with pytest.raises(T.TransformError, match='did not match'):
        run(d, 'textractregex', {'column': 'REF', 'regex': r'INV-(\d+)', 'outputs': 'N', 'on_nomatch': 'fail'})
    assert 'group' in T.validate_pipeline([{'component': 'textractregex', 'settings': {'column': 'A', 'regex': r'(a)', 'outputs': 'x, y'}}])


def test_extract_delimited():
    d = pd.DataFrame({'FULL': ['Ali, Ahmed, Cairo', 'Sara', None, 'a,b,c,d']})
    out = run(d, 'textractdelimited', {'column': 'FULL', 'separator': ',', 'outputs': 'FIRST, LAST, CITY'})
    assert out['FIRST'].tolist()[:2] == ['Ali', 'Sara'] and out['CITY'].tolist()[0] == 'Cairo' and pd.isna(out['LAST'].tolist()[1])
    out = run(d, 'textractdelimited', {'column': 'FULL', 'separator': ',', 'outputs': 'A, B, C', 'on_mismatch': 'reject'})
    assert len(out) == 2        # 'Sara' (1 piece) and 'a,b,c,d' (4 pieces) rejected, NULL kept


def test_schema_check():
    d = pd.DataFrame({'ID': ['1', 'x', '3', None], 'CODE': ['AB1', 'AB2', 'zz', 'AB4'], 'AGE': [20, 200, 30, 40]})
    rules = [{'column': 'ID', 'type': 'int', 'nullable': False}, {'column': 'CODE', 'pattern': r'AB\d'},
             {'column': 'AGE', 'min': 0, 'max': 120}]
    ctx = Ctx()
    out = run(d, 'tschemacheck', {'rules': rules}, ctx)
    assert out['ID'].tolist() == ['1', '3'] or out['ID'].tolist() == ['1']
    kind, rej = ctx.rejects[0]
    assert kind == 'schemacheck' and 'ERROR_MESSAGE' in rej.columns
    msgs = ' | '.join(rej['ERROR_MESSAGE'].tolist())
    assert 'not a valid int' in msgs and 'above 120' in msgs and 'is null' in msgs and 'does not match' in msgs
    flagged = run(d, 'tschemacheck', {'rules': rules, 'on_error': 'flag'})
    assert len(flagged) == 4 and flagged['SCHEMA_ERRORS'].notna().sum() >= 3
    with pytest.raises(T.TransformError, match='violate'):
        run(d, 'tschemacheck', {'rules': rules, 'on_error': 'fail'})
    assert len(run(d, 'tschemacheck', {'rules': [{'column': 'AGE', 'allowed': '20, 40'}], 'on_error': 'reject'})) == 2


def test_string_distances():
    assert T.levenshtein('kitten', 'sitting') == 3 and T.levenshtein('', 'abc') == 3
    assert T.jaro_winkler('MARTHA', 'MARHTA') == pytest.approx(0.9611, abs=1e-3)
    assert T.soundex('Robert') == 'R163' and T.soundex('Rupert') == 'R163' and T.soundex('Tymczak') == 'T522'


def test_fuzzy_match():
    d = pd.DataFrame({'CITY': ['Cairo', 'Cario', 'Alexandria', 'Alexandra', 'Mars', None]})
    out = run(d, 'tfuzzymatch', {'column': 'CITY', 'reference': 'Cairo\nAlexandria\nGiza', 'threshold': 2})
    assert out['CITY_MATCH'].tolist()[:5] == ['Cairo', 'Cairo', 'Alexandria', 'Alexandria', None]
    assert out['CITY_SCORE'].tolist()[1] == 2
    out = run(d, 'tfuzzymatch', {'column': 'CITY', 'reference': 'Cairo\nGiza', 'algorithm': 'jaro_winkler', 'threshold': 0.9, 'keep': 'matched'})
    assert out['CITY'].tolist() == ['Cairo', 'Cario']
    out = run(d, 'tfuzzymatch', {'column': 'CITY', 'reference': 'Cairo', 'algorithm': 'soundex', 'keep': 'unmatched', 'output': 'M'})
    assert 'Mars' in out['CITY'].tolist() and 'Cairo' not in out['CITY'].tolist()
    ctx = Ctx()
    ctx.fetch_input = lambda i: pd.DataFrame({'NAME': ['Cairo', 'Giza']})
    out = T.run_pipeline(d, [{'component': 'tfuzzymatch', 'inputs': ['r'], 'settings': {'column': 'CITY', 'reference_column': 'name'}}], ctx, quiet=True)
    assert out['CITY_MATCH'].tolist()[0] == 'Cairo'
    with pytest.raises(T.TransformError, match='reference'):
        run(d, 'tfuzzymatch', {'column': 'CITY'})


def test_add_crc(df):
    a = run(df, 'taddcrcrow', {'columns': 'ID, NAME'})
    b = run(df, 'taddcrcrow', {'columns': 'ID, NAME', 'algorithm': 'md5', 'output': 'H'})
    assert a['CRC'].nunique() == 5 and len(b['H'].iloc[0]) == 32
    same = run(pd.DataFrame({'A': [1, 1], 'B': ['x', 'x']}), 'taddcrcrow', {})
    assert same['CRC'].nunique() == 1


def test_row_generator(df):
    out = run(pd.DataFrame({'X': [1]}), 'trowgenerator', {'rows': 5, 'seed': 7, 'columns': [
        {'name': 'ID', 'expression': 'Numeric.sequence("g", 1, 1)', 'type': 'int'},
        {'name': 'CODE', 'expression': '"C" + StringHandling.LEFT(String.valueOf(row.id * 100), 3)'},
        {'name': 'N', 'expression': 'Random.int(1, 3)'}, {'name': 'K', 'expression': 'Random.choice("a", "b")'}]})
    assert out['ID'].tolist() == [1, 2, 3, 4, 5] and out['CODE'].tolist()[0] == 'C100' and out['N'].between(1, 3).all()
    out = run(df, 'trowgenerator', {'rows': 2, 'mode': 'append', 'columns': [{'name': 'ID', 'expression': '99'}]})
    assert len(out) == 7 and out['ID'].tolist()[-2:] == [99, 99]


def test_replace_list():
    d = pd.DataFrame({'C': ['Cairo', 'cairo', 'Giza City', None, 'x']})
    out = run(d, 'treplacelist', {'column': 'C', 'pairs': [{'search': 'Cairo', 'replace': 'CAI'}], 'pairs_text': 'x=EX'})
    assert out['C'].tolist() == ['CAI', 'CAI', 'Giza City', None, 'EX']
    out = run(d, 'treplacelist', {'column': 'C', 'mode': 'whole_word', 'pairs_text': 'city=Town', 'output': 'D'})
    assert out['D'].tolist()[2] == 'Giza Town' and out['C'].tolist()[2] == 'Giza City'
    assert 'pair' in T.validate_pipeline([{'component': 'treplacelist', 'settings': {'column': 'C'}}])
