import pytest

from aireviewarena.adapters.storage.filesystem import read_json, write_json
from aireviewarena.application.demo import setup_demo


@pytest.fixture
def prepared(tmp_path):
    workspace = tmp_path / "workspace"
    config_path = setup_demo(workspace)
    return workspace, config_path


def update_config(path, section, **changes):
    data = read_json(path)
    data.setdefault(section, {}).update(changes)
    write_json(path, data)
