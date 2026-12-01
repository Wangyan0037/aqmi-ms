import os
from aqmi.config import Config
from aqmi.qt.stability.stability_detection import process_detection

base_path = Config.get_config().base_path
input_folder = os.path.join(base_path, 'tests', 'data', 'stability')
output_folder = os.path.join(base_path, 'tests', 'output', 'stability')

if os.path.exists(output_folder) is False:
    os.makedirs(output_folder, exist_ok=True)


def test_stability():
    process_detection(input_folder, output_folder)
