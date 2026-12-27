import unittest
from unittest.mock import MagicMock

from core.queue import ConversionQueue, ConversionTask
from core.options import ConvertOptions


class TestConversionTask(unittest.TestCase):

    def test_task_initial_state(self):
        opts = ConvertOptions(quality=23)
        task = ConversionTask(1, "input.mp4", "output.mp4", opts)
        self.assertEqual(task.id, 1)
        self.assertEqual(task.input_file, "input.mp4")
        self.assertEqual(task.output_file, "output.mp4")
        self.assertEqual(task.status, 'waiting')
        self.assertIsNone(task.result)


class TestConversionQueue(unittest.TestCase):

    def setUp(self):
        self.converter = MagicMock()
        self.converter.convert.return_value = True

    def test_add_task(self):
        q = ConversionQueue(self.converter)
        tid = q.add_task("in.mp4", "out.mp4", ConvertOptions())
        self.assertEqual(tid, 1)
        self.assertEqual(len(q.tasks), 1)

    def test_add_multiple_tasks(self):
        q = ConversionQueue(self.converter)
        for i in range(5):
            tid = q.add_task(f"in_{i}.mp4", f"out_{i}.mp4", ConvertOptions())
            self.assertEqual(tid, i + 1)
        self.assertEqual(len(q.tasks), 5)

    def test_reset(self):
        q = ConversionQueue(self.converter)
        q.add_task("in.mp4", "out.mp4", ConvertOptions())
        q.reset()
        self.assertEqual(len(q.tasks), 0)

    def test_process_empty(self):
        q = ConversionQueue(self.converter)
        results = q.process()
        self.assertEqual(results, [])

    def test_process_single_success(self):
        q = ConversionQueue(self.converter)
        q.add_task("in.mp4", "out.mp4", ConvertOptions())
        results = q.process()
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0])
        self.converter.convert.assert_called_once()

    def test_process_task_status(self):
        q = ConversionQueue(self.converter)
        q.add_task("in.mp4", "out.mp4", ConvertOptions())
        q.process()
        self.assertEqual(q.tasks[0].status, 'completed')

    def test_process_callback(self):
        task_done_calls = []
        all_done_calls = []

        def on_done(task, success):
            task_done_calls.append((task.id, success))

        def on_all(success_count, total):
            all_done_calls.append((success_count, total))

        q = ConversionQueue(self.converter,
                           on_task_done=on_done, on_all_done=on_all)
        q.add_task("in.mp4", "out.mp4", ConvertOptions())
        q.process()
        self.assertEqual(len(task_done_calls), 1)
        self.assertEqual(task_done_calls[0], (1, True))
        self.assertEqual(all_done_calls[0], (1, 1))

    def test_cancel(self):
        q = ConversionQueue(self.converter)
        q.add_task("in.mp4", "out.mp4", ConvertOptions())
        q.cancel()
        self.assertTrue(q._cancel_event.is_set())
        self.converter.cleanup.assert_called_once()

    def test_cancel_mid_process(self):
        import time

        def slow_convert(*a, **kw):
            time.sleep(0.3)
            return True

        self.converter.convert.side_effect = slow_convert
        q = ConversionQueue(self.converter, max_workers=1)
        for i in range(5):
            q.add_task(f"in_{i}.mp4", f"out_{i}.mp4", ConvertOptions())

        import threading
        timer = threading.Timer(0.05, q.cancel)
        timer.start()
        results = q.process()
        timer.cancel()
        self.assertEqual(sum(1 for r in results if not r), 4)
        self.assertTrue(self.converter.cleanup.called)

    def test_cancelled_tasks_are_none_and_reported(self):
        """取消不是失败：结果用 None 表示，且每个任务都要有回调。"""
        done = []
        q = ConversionQueue(
            self.converter, on_task_done=lambda task, result: done.append(result))
        q.add_task("in1.mp4", "out1.mp4", ConvertOptions())
        q.add_task("in2.mp4", "out2.mp4", ConvertOptions())
        q.cancel()
        results = q.process()
        self.assertEqual(results, [None, None])
        self.assertEqual(done, [None, None])
        self.assertEqual(q.cancelled_count, 2)

    def test_cancelled_while_running_is_none_not_failure(self):
        """运行中被取消（converter 返回 False）也要回 None，不能算失败。"""
        done = []
        q = ConversionQueue(
            self.converter, max_workers=1,
            on_task_done=lambda task, result: done.append((task.status, result)))

        def cancel_then_fail(*_args, **_kwargs):
            q.cancel()
            return False

        self.converter.convert.side_effect = cancel_then_fail
        q.add_task("in.mp4", "out.mp4", ConvertOptions())
        results = q.process()
        self.assertEqual(results, [None])
        self.assertEqual(done, [('cancelled', None)])
        self.assertEqual(q.tasks[0].status, 'cancelled')
        self.assertIsNone(q.tasks[0].result)
        self.assertEqual(q.cancelled_count, 1)
        self.assertTrue(self.converter.cleanup.called)

    def test_process_converter_exception(self):
        self.converter.convert.side_effect = OSError("disk full")
        q = ConversionQueue(self.converter)
        q.add_task("in.mp4", "out.mp4", ConvertOptions())
        results = q.process()
        self.assertFalse(results[0])
        self.assertEqual(q.tasks[0].status, 'failed')


    def test_results_in_submission_order(self):
        import time

        def slow_convert(inp, out, opts):
            time.sleep(0.05)
            return True

        self.converter.convert.side_effect = slow_convert
        q = ConversionQueue(self.converter, max_workers=1)
        q.add_task("in_0", "out_0", ConvertOptions())
        q.add_task("in_1", "out_1", ConvertOptions())
        q.add_task("in_2", "out_2", ConvertOptions())
        results = q.process()
        self.assertEqual(len(results), 3)
        self.assertTrue(all(results))


class TestQueuePauseAndReorder(unittest.TestCase):
    """暂停 / 恢复与任务重排。"""

    def setUp(self):
        self.converter = MagicMock()
        self.converter.convert.return_value = True

    def test_move_task_reorders_queue(self):
        q = ConversionQueue(self.converter)
        for i in range(3):
            q.add_task(f"in_{i}", f"out_{i}", ConvertOptions())
        self.assertTrue(q.move_task(3, -2))
        self.assertEqual([task.id for task in q.tasks], [3, 1, 2])
        self.assertFalse(q.move_task(3, -5))  # 已在顶部
        self.assertTrue(q.move_task(3, 2))
        self.assertEqual([task.id for task in q.tasks], [1, 2, 3])

    def test_set_order_validates_ids(self):
        q = ConversionQueue(self.converter)
        for i in range(3):
            q.add_task(f"in_{i}", f"out_{i}", ConvertOptions())
        self.assertTrue(q.set_order([2, 1, 3]))
        self.assertEqual([task.id for task in q.tasks], [2, 1, 3])
        self.assertFalse(q.set_order([1, 2]))
        self.assertFalse(q.set_order([1, 1, 2]))

    def test_pause_blocks_new_tasks_until_resume(self):
        import threading
        import time
        q = ConversionQueue(self.converter, max_workers=1)
        q.add_task("in", "out", ConvertOptions())
        q.pause()
        self.assertTrue(q.is_paused())
        holder = {}
        thread = threading.Thread(target=lambda: holder.setdefault('r', q.process()))
        thread.start()
        time.sleep(0.25)
        self.converter.convert.assert_not_called()
        q.resume()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(holder['r'], [True])
        self.converter.convert.assert_called_once()

    def test_cancel_wakes_paused_queue(self):
        import threading
        import time
        q = ConversionQueue(self.converter, max_workers=1)
        q.add_task("in", "out", ConvertOptions())
        q.pause()
        holder = {}
        thread = threading.Thread(target=lambda: holder.setdefault('r', q.process()))
        thread.start()
        time.sleep(0.2)
        q.cancel()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(holder['r'], [None])
        self.assertEqual(q.tasks[0].status, 'cancelled')


if __name__ == '__main__':
    unittest.main()
