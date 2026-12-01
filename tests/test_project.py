import os
from aqmi.config import Config
from aqmi.qt.project.project_detection import process_folder_and_report

base_path = Config.get_config().base_path
input_folder = os.path.join(base_path, 'tests', 'data', 'project')
output_folder = os.path.join(base_path, 'tests', 'output', 'project')

if os.path.exists(output_folder) is False:
    os.makedirs(output_folder, exist_ok=True)


def test_project():

    process_folder_and_report(input_folder, output_folder)
