from __future__ import annotations

import json

from tars.server import postgres_checkpoint, session_store


class _RejectNulJsonb:
    def __init__(self):
        self.writes = []

    def connection(self):
        return self

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, parameters):
        for parameter in parameters:
            if hasattr(parameter, 'obj'):
                payload = parameter.obj
                if postgres_checkpoint._contains_nul(payload):
                    raise ValueError('PostgreSQL JSONB rejects U+0000')
                self.writes.append((query, json.loads(json.dumps(payload))))

    def fetchall(self):
        return [(payload,) for query, payload in self.writes
                if 'tars_checkpoint_journal' in query]


def test_remote_result_with_nul_survives_journal_append_and_recovery(monkeypatch, tmp_path):
    database = _RejectNulJsonb()
    monkeypatch.setattr(postgres_checkpoint, '_connection_pool', lambda: database)
    monkeypatch.setattr(postgres_checkpoint, 'enabled', lambda: True)
    session_store.save_session(
        working_dir=str(tmp_path), session_id='session',
        state={'session_id': 'session', 'history': [], 'turns': []},
    )
    state = {
        '_current_turn_id': 89,
        '_tool_result_inbox': {'call-1': {'content': 'FROM \\' + '\x00' + ' end'}},
    }
    result = {'tool_call_id': 'call-1', 'content': 'FROM \\' + '\x00' + ' end'}

    session_store.append_session_checkpoint_journal(
        working_dir=str(tmp_path), session_id='session', state=state,
        event={'kind': 'remote_results', 'turn_id': 89, 'results': [result]},
    )

    stored = database.writes[0][1]
    assert stored['journal_sequence'] == 1
    assert '_tars_nul_json_v1' in stored
    assert '_tars_nul_json_v1' in database.writes[1][1]
    recovered = postgres_checkpoint.records('session', 0)
    assert recovered[0]['event']['results'] == [result]
    assert recovered[0]['state']['_tool_result_inbox'] == state['_tool_result_inbox']
    loaded = session_store.load_session(working_dir=str(tmp_path), session_id='session')
    assert loaded['_tool_result_inbox'] == state['_tool_result_inbox']




def test_remote_dispatch_preserves_nul_in_command(monkeypatch):
    database = _RejectNulJsonb()
    monkeypatch.setattr(postgres_checkpoint, '_connection_pool', lambda: database)
    call = {'call_id': 'call-2', 'name': 'Shell', 'arguments': {
        'command': 'SELECT café FROM \\' + '\x00' + r'\u0000',
    }}
    record = {
        'journal_sequence': 2, 'state': {},
        'event': {'kind': 'remote_dispatch', 'turn_id': 89, 'batch': [call]},
    }

    postgres_checkpoint.append('session', 0, record)

    assert database.writes[0][1]['journal_sequence'] == 2
    assert '_tars_nul_json_v1' in database.writes[1][1]
    assert postgres_checkpoint.records('session', 0)[0] == record
