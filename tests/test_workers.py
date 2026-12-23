import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import QCoreApplication
import sys

from core.options import ConvertOptions
from core.converter import MediaConverter
from gui.workers.convert_worker import ConvertWorker, BatchWorker
from gui.workers.crop_worker import CropWorker
from gui.workers.detect_worker import DetectWorker
from gui.workers.info_worker import InfoWorker
from gui.workers.thumbnail_worker import ThumbnailWorker


class TestConvertWorker(unittest.TestCase):

    def setUp(self):
        self.converter = MagicMock()
        self.converter.convert.return_value = True
        self.opts = ConvertOptions()

    def test_convert_worker_emits_finished(self):
        worker = ConvertWorker(self.converter, 'in.mp4', 'out.mp4', self.opts)
        results = []
        worker.done.connect(lambda ok, path: results.append((ok, path)))
        worker.run()
        self.assertEqual(results, [(True, 'out.mp4')])
        self.converter.set_callbacks.assert_called_once()

    def test_convert_worker_exception(self):
        self.converter.convert.side_effect = RuntimeError("boom")
        worker = ConvertWorker(self.converter, 'in.mp4', 'out.mp4', self.opts)
        results = []
        worker.done.connect(lambda ok, path: results.append((ok, path)))
        worker.run()
        self.assertEqual(results, [(False, '')])

    def test_convert_worker_oserror_is_caught(self):
        self.converter.convert.side_effect = OSError("disk")
        worker = ConvertWorker(self.converter, 'in.mp4', 'out.mp4', self.opts)
        results = []
        worker.done.connect(lambda ok, path: results.append((ok, path)))
        worker.run()
        self.assertEqual(results, [(False, '')])

    def test_convert_worker_unexpected_error_still_contained(self):
        # 具体类型之外的异常仍由线程顶层兜底：QThread.run 逃出的异常会让进程 abort
        self.converter.convert.side_effect = KeyError("boom")
        worker = ConvertWorker(self.converter, 'in.mp4', 'out.mp4', self.opts)
        results = []
        worker.done.connect(lambda ok, path: results.append((ok, path)))
        worker.run()
        self.assertEqual(results, [(False, '')])

    def test_convert_worker_progress_signal(self):
        progress_calls = []
        self.converter.convert.side_effect = lambda *a, **kw: True
        worker = ConvertWorker(self.converter, 'in.mp4', 'out.mp4', self.opts)
        worker.progress.connect(lambda msg: progress_calls.append(msg))
        worker.run()
        self.converter.convert.assert_called_once()


class TestBatchWorker(unittest.TestCase):

    def setUp(self):
        self.converter = MagicMock()
        self.converter.convert.return_value = True

    def test_batch_worker_cancel(self):
        worker = BatchWorker(self.converter, [('a.mp4', 'b.mp4', ConvertOptions())])
        worker._queue = MagicMock()
        worker.cancel()
        worker._queue.cancel.assert_called_once()

    def test_batch_worker_emits_all_done(self):
        worker = BatchWorker(self.converter, [('a.mp4', 'b.mp4', ConvertOptions())])
        all_done_calls = []
        worker.all_done.connect(lambda sc, t: all_done_calls.append((sc, t)))
        worker.run()
        self.assertTrue(len(all_done_calls) > 0)

    def test_batch_worker_unexpected_error_reports_all_done(self):
        worker = BatchWorker(self.converter, [('a.mp4', 'b.mp4', ConvertOptions())])
        all_done_calls = []
        worker.all_done.connect(lambda sc, t: all_done_calls.append((sc, t)))
        self.converter.set_callbacks.side_effect = KeyError('boom')
        worker.run()
        self.assertEqual(all_done_calls, [(0, 1)])

    def test_workers_do_not_reset_cancellation_in_worker_thread(self):
        """取消授权由 UI 线程在派发前完成：worker 里 reset 会吞掉用户取消。"""
        convert_worker = ConvertWorker(
            self.converter, 'in.mp4', 'out.mp4', ConvertOptions())
        convert_worker.run()
        batch_worker = BatchWorker(
            self.converter, [('a.mp4', 'b.mp4', ConvertOptions())])
        batch_worker.run()
        self.converter.reset_cancellation.assert_not_called()


class TestCropWorker(unittest.TestCase):

    def test_crop_worker_emits_result(self):
        converter = MagicMock()
        converter.detect_crop.return_value = {'w': 1280, 'h': 720, 'x': 0, 'y': 0}
        worker = CropWorker(converter, 'input.mp4')
        results = []
        worker.crop_ready.connect(lambda d: results.append(d))
        worker.run()
        self.assertEqual(results, [{'w': 1280, 'h': 720, 'x': 0, 'y': 0}])

    def test_crop_worker_exception_emits_empty(self):
        converter = MagicMock()
        converter.detect_crop.side_effect = RuntimeError("fail")
        worker = CropWorker(converter, 'input.mp4')
        results = []
        worker.crop_ready.connect(lambda d: results.append(d))
        worker.run()
        self.assertEqual(results, [{}])

    def test_crop_worker_none_result(self):
        converter = MagicMock()
        converter.detect_crop.return_value = None
        worker = CropWorker(converter, 'input.mp4')
        results = []
        worker.crop_ready.connect(lambda d: results.append(d))
        worker.run()
        self.assertEqual(results, [{}])


class TestDetectWorker(unittest.TestCase):

    def test_detect_worker_emits_detected(self):
        converter = MagicMock()
        converter.init.return_value = True
        converter.gpu_type = 'nvidia'
        converter.gpu_name = 'NVIDIA (NVENC)'
        worker = DetectWorker(converter)
        results = []
        worker.detected.connect(lambda gt, gn: results.append((gt, gn)))
        worker.run()
        self.assertEqual(results, [('nvidia', 'NVIDIA (NVENC)')])
        converter.init.assert_called_once()

    def test_detect_worker_exception(self):
        converter = MagicMock()
        converter.init.side_effect = RuntimeError("fail")
        worker = DetectWorker(converter)
        results = []
        worker.detected.connect(lambda gt, gn: results.append((gt, gn)))
        worker.run()
        self.assertEqual(results, [('', '')])

    def test_detect_worker_oserror_is_caught(self):
        converter = MagicMock()
        converter.init.side_effect = OSError("no ffmpeg")
        worker = DetectWorker(converter)
        results = []
        worker.detected.connect(lambda gt, gn: results.append((gt, gn)))
        worker.run()
        self.assertEqual(results, [('', '')])

    def test_detect_worker_unexpected_error_still_contained(self):
        converter = MagicMock()
        converter.init.side_effect = KeyError("boom")
        worker = DetectWorker(converter)
        results = []
        worker.detected.connect(lambda gt, gn: results.append((gt, gn)))
        worker.run()
        self.assertEqual(results, [('', '')])

    def test_detect_worker_no_gpu(self):
        converter = MagicMock()
        converter.init.return_value = True
        converter.gpu_type = None
        converter.gpu_name = ''
        worker = DetectWorker(converter)
        results = []
        worker.detected.connect(lambda gt, gn: results.append((gt, gn)))
        worker.run()
        self.assertEqual(results, [('', '')])


class TestInfoWorker(unittest.TestCase):

    def test_info_worker_unexpected_error_still_contained(self):
        converter = MagicMock()
        converter.ffmpeg_path = '/usr/bin/ffmpeg'
        converter.get_file_summary.side_effect = KeyError("boom")
        worker = InfoWorker(converter, 'in.mp4')
        ready = []
        worker.info_ready.connect(lambda path, info: ready.append((path, info)))
        worker.run()
        self.assertEqual(ready, [('in.mp4', {})])


class TestThumbnailWorker(unittest.TestCase):

    def test_thumbnail_worker_unexpected_error_still_contained(self):
        converter = MagicMock()
        converter.extract_thumbnail.side_effect = KeyError("boom")
        worker = ThumbnailWorker(converter, 'in.mp4')
        ready = []
        worker.thumb_ready.connect(ready.append)
        worker.run()
        self.assertEqual(ready, [])


if __name__ == '__main__':
    unittest.main()
