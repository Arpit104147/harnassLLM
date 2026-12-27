"""How much memory the program of the model holds, also through the graphics chip."""

import os
import sys

import pytest
from harnass.runtime import system

IRIS = """pos:\t0
flags:\t02100002
drm-driver:\txe
drm-client-id:\t41
drm-pdev:\t0000:00:02.0
drm-total-system:\t0
drm-resident-system:\t512 KiB
drm-total-gtt:\t3300 MiB
drm-shared-gtt:\t0
drm-resident-gtt:\t3 MiB
drm-total-stolen:\t0
drm-resident-stolen:\t64 KiB
"""
CARD = "drm-driver:\ti915\ndrm-client-id:\t7\ndrm-pdev:\t0000:03:00.0\ndrm-resident-local0:\t900 MiB\ndrm-resident-system0:\t2 MiB\n"


def test_memory_of_the_graphics_chip_is_counted_once_and_without_the_card():
    assert system.parse_gpu_memory([IRIS, IRIS]) == 3 * 1024**2 + 512 * 1024
    assert system.parse_gpu_memory([IRIS, CARD]) == 5 * 1024**2 + 512 * 1024
    assert system.parse_gpu_memory([]) == system.parse_gpu_memory(["pos:\t0\nflags:\t02\n"]) == 0


def test_an_old_driver_that_says_nothing_about_memory_counts_as_zero():
    assert system.parse_gpu_memory(["drm-driver:\ti915\ndrm-client-id:\t7\ndrm-engine-render:\t120 ns\n"]) == 0


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux tells the two apart")
def test_what_mirrors_a_file_is_a_part_of_the_whole():
    mapped = system.mapped_memory(os.getpid())
    assert 0 < mapped < system.process_memory(os.getpid())
    assert system.mapped_memory(2**22 + 1) == system.process_memory(2**22 + 1) == 0
