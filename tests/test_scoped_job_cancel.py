from contextlib import closing



def store_dump(store):
    import sqlite3
    with closing(sqlite3.connect(store.root / 'state.sqlite3')) as connection:
        return list(connection.iterdump())


def selection(qs, **changes):
    values = {key: value[0] for key, value in qs.items()}
    values.update(changes)
    return {'version': 1, 'job_ref': {'job_id': values.pop('job_id'),
            'state_id': values.pop('state_id')}, **values}
