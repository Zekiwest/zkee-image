"""Exercise the real Tk widgets without opening a visible window or using a live Key."""

import argparse
import gc
import unittest
from unittest import mock
import tkinter as tk
from tkinter import ttk

import image_options as options
import setup_gui


class SetupWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            self.window = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.window.withdraw()

    def tearDown(self):
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        self.window = None
        gc.collect()  # Release Tk objects on the GUI thread before HTTP tests start threads.

    def widgets(self, parent):
        for child in parent.winfo_children():
            yield child
            yield from self.widgets(child)

    def test_masked_key_selected_model_and_ratio_are_saved_and_summary_shown(self):
        recorded = []
        callback_errors = []

        def save(base, key, group, defaults):
            recorded.append((base, key, group, defaults))
            return {"base_url": base, **defaults}

        def interact():
            try:
                widgets = list(self.widgets(self.window))
                entries = [widget for widget in widgets if isinstance(widget, ttk.Entry)
                           and not isinstance(widget, ttk.Combobox)]
                self.assertEqual(entries[0].get(), "https://zkee.ai/v1")
                self.assertTrue(entries[2].cget("show"))
                entries[2].insert(0, "sk-local-ui-test-only")
                combos = [widget for widget in widgets if isinstance(widget, ttk.Combobox)]
                self.assertEqual(len(combos), 2)  # Model and ratio; no resolution selector.
                self.assertEqual(tuple(combos[0].cget("values")), options.MODELS)
                combos[0].set("gpt-image-2.5-ext-sunburst")
                combos[1].set("9:16")
                next(widget for widget in widgets if isinstance(widget, ttk.Button)
                     and widget.cget("text") == "保存配置").invoke()
            except Exception as exc:
                callback_errors.append(exc)
                self.window.destroy()

        self.window.after(20, interact)
        args = argparse.Namespace(base_url=None, group=None, continue_generation=False)
        with mock.patch.object(setup_gui.tk, "Tk", return_value=self.window):
            with mock.patch.object(setup_gui.messagebox, "showinfo") as success:
                result = setup_gui.run(args, lambda: {}, save, options.DEFAULT_BASE, lambda value: value)
        if callback_errors:
            raise callback_errors[0]
        self.assertEqual(result, 0)
        self.assertEqual(recorded, [("https://zkee.ai/v1", "sk-local-ui-test-only", "", {
            "model": "gpt-image-2.5-ext-sunburst", "size": "9:16", "resolution": "1k",
        })])
        success.assert_called_once()
        summary = success.call_args.args[1]
        self.assertIn(options.RESOLUTION_NOTICE, summary)
        self.assertNotIn("sk-local-ui-test-only", summary)

    def test_closing_window_does_not_save(self):
        save = mock.Mock()
        self.window.after(20, self.window.destroy)
        args = argparse.Namespace(base_url=None, group=None, continue_generation=False)
        with mock.patch.object(setup_gui.tk, "Tk", return_value=self.window):
            self.assertEqual(setup_gui.run(args, lambda: {}, save, options.DEFAULT_BASE, lambda value: value), 1)
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
