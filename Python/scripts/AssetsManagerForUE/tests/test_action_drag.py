"""Qt drag gestures, cancellation, selection snapshots and native dispatch."""
import types
import unittest
from unittest import mock

from PySide6 import QtCore, QtGui, QtTest, QtWidgets
import test_action_multiselect as selection_tests
from AssetsManagerForUE.sources.action_drag_service import drop_action_files


class ActionDragTests(unittest.TestCase):
    setUpClass = classmethod(selection_tests.ActionMultiselectTests.setUpClass.__func__)
    setUp = selection_tests.ActionMultiselectTests.setUp
    click = selection_tests.ActionMultiselectTests.click
    selected = selection_tests.ActionMultiselectTests.selected

    def move(self, position):
        event = QtGui.QMouseEvent(QtCore.QEvent.MouseMove, QtCore.QPointF(position),
            QtCore.QPointF(self.tree.viewport().mapToGlobal(position)), QtCore.Qt.NoButton,
            QtCore.Qt.LeftButton, QtCore.Qt.NoModifier)
        QtWidgets.QApplication.sendEvent(self.tree.viewport(), event)

    def begin(self, row=1, destination=None):
        point = self.tree.visualItemRect(self.tree.topLevelItem(row)).center()
        QtTest.QTest.mousePress(self.tree.viewport(), QtCore.Qt.LeftButton,
                               QtCore.Qt.NoModifier, point)
        position = (destination if destination is not None else
                    point + QtCore.QPoint(QtWidgets.QApplication.startDragDistance() + 8, 0))
        self.move(position)

    def release(self, point=None):
        point = point if point is not None else QtCore.QPoint(self.tree.width()+60, 50)
        position = self.tree.viewport().mapToGlobal(point)
        event = QtGui.QMouseEvent(QtCore.QEvent.MouseButtonRelease, QtCore.QPointF(point),
            QtCore.QPointF(position), QtCore.Qt.LeftButton, QtCore.Qt.NoButton, QtCore.Qt.NoModifier)
        QtWidgets.QApplication.sendEvent(self.tree.viewport(), event)
        return position

    def test_real_gesture_emits_exact_release_and_fbx_only(self):
        drops = []
        self.widget.actionFilesDropped.connect(drops.append)
        self.begin()
        self.assertTrue(self.tree._drag_paths)
        snapshot = list(self.tree._drag_paths)
        position = self.release()
        self.assertEqual(drops, [dict(paths=snapshot, screen_x=position.x(), screen_y=position.y())])
        self.assertTrue(all(p.endswith('.fbx') for p in snapshot))
        self.assertIsNone(self.tree._drag_label)
        self.assertEqual(self.tree._drag_paths, [])

    def test_multiselection_snapshot_is_display_order_and_survives_drag(self):
        self.click(1)
        self.click(3, QtCore.Qt.ShiftModifier)
        expected = self.widget._selected_action_paths()
        self.begin(2)
        self.assertEqual(self.tree._drag_paths, expected)
        self.release()
        self.assertEqual(self.widget._selected_action_paths(), expected)

    def test_up_and_down_row_drags_never_extend_selection(self):
        drops = []
        self.widget.actionFilesDropped.connect(drops.append)
        for target_row in (1, 5):
            self.click(1)
            end = self.tree.visualItemRect(self.tree.topLevelItem(target_row)).center()
            self.begin(3, end)
            self.assertEqual(self.selected(), ['Action_3.fbx'])
            self.assertEqual(self.tree._drag_paths, self.widget._selected_action_paths())
            self.move(end + QtCore.QPoint(50, 0))
            self.assertEqual(self.selected(), ['Action_3.fbx'])
            self.release()
        self.assertEqual(len(drops), 2)
        self.assertTrue(all(len(drop['paths']) == 1 for drop in drops))

    def test_vertical_drag_preserves_preselected_group(self):
        self.click(1)
        self.click(3, QtCore.Qt.ShiftModifier)
        expected = self.widget._selected_action_paths()
        self.begin(2, self.tree.visualItemRect(self.tree.topLevelItem(5)).center())
        self.assertEqual(self.tree._drag_paths, expected)
        self.assertEqual(self.widget._selected_action_paths(), expected)
        self.assertFalse(self.tree._rubber_band.isVisible())
        self.release()

    def test_blank_press_rubber_selects_rows_but_never_exports(self):
        drops = []
        self.widget.actionFilesDropped.connect(drops.append)
        last = self.tree.visualItemRect(self.tree.topLevelItem(5))
        blank = QtCore.QPoint(8, last.bottom() + 35)
        self.assertIsNone(self.tree.itemAt(blank))
        self.click(1)
        QtTest.QTest.mousePress(self.tree.viewport(), QtCore.Qt.LeftButton,
                               QtCore.Qt.NoModifier, blank)
        self.move(self.tree.visualItemRect(self.tree.topLevelItem(3)).center())
        self.assertTrue(self.tree._rubber_band.isVisible())
        self.assertEqual(self.selected(), ['Action_3.fbx', 'Action_2.fbx', 'Action_1.fbx'])
        self.assertFalse(self.tree._drag_paths)
        # Crossing rows on the way outside cannot convert a blank-origin gesture.
        self.move(QtCore.QPoint(self.tree.width() + 60, 50))
        self.release()
        self.assertEqual(drops, [])
        self.assertFalse(self.tree._rubber_band.isVisible())

    def test_cancelled_row_gesture_cannot_restart_while_button_still_down(self):
        drops = []
        self.widget.actionFilesDropped.connect(drops.append)
        self.begin(3, self.tree.visualItemRect(self.tree.topLevelItem(1)).center())
        expected = self.selected()
        QtTest.QTest.keyClick(self.tree, QtCore.Qt.Key_Escape)
        self.move(self.tree.visualItemRect(self.tree.topLevelItem(5)).center())
        self.assertEqual(self.selected(), expected)
        self.release()
        self.assertEqual(drops, [])

    def test_right_blank_box_selects_only_intersecting_rows_and_can_shrink(self):
        right = self.tree.header().length() + 35
        start = QtCore.QPoint(right, self.tree.visualItemRect(self.tree.topLevelItem(2)).center().y())
        self.assertIsNone(self.tree.itemAt(start))
        QtTest.QTest.mousePress(self.tree.viewport(), QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, start)
        self.move(QtCore.QPoint(260, self.tree.visualItemRect(self.tree.topLevelItem(4)).center().y()))
        self.assertEqual(self.selected(), ['Action_4.fbx', 'Action_3.fbx', 'Action_2.fbx'])
        self.move(QtCore.QPoint(260, self.tree.visualItemRect(self.tree.topLevelItem(3)).center().y()))
        self.assertEqual(self.selected(), ['Action_4.fbx', 'Action_3.fbx'])
        self.release(QtCore.QPoint(260, self.tree.visualItemRect(self.tree.topLevelItem(3)).center().y()))
        self.assertEqual(self.selected(), ['Action_4.fbx', 'Action_3.fbx'])

    def test_box_entirely_in_right_blank_selects_no_rows(self):
        right = self.tree.header().length() + 50
        self.click(1)
        QtTest.QTest.mousePress(self.tree.viewport(), QtCore.Qt.LeftButton, QtCore.Qt.NoModifier,
                               QtCore.QPoint(right, 45))
        self.move(QtCore.QPoint(right + 30, 100))
        self.assertEqual(self.selected(), [])
        self.release(QtCore.QPoint(right + 30, 100))
        self.assertEqual(self.selected(), [])

    def test_reverse_box_excludes_hidden_rows_and_old_selection(self):
        self.tree.topLevelItem(3).setHidden(True)
        self.app.processEvents()
        self.click(1)
        start = QtCore.QPoint(self.tree.header().length() + 30,
                             self.tree.visualItemRect(self.tree.topLevelItem(4)).center().y())
        end = QtCore.QPoint(240, self.tree.visualItemRect(self.tree.topLevelItem(2)).center().y())
        QtTest.QTest.mousePress(self.tree.viewport(), QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, start)
        self.move(end)
        self.assertEqual(self.selected(), ['Action_4.fbx', 'Action_2.fbx'])
        self.release(end)
        self.assertEqual(self.selected(), ['Action_4.fbx', 'Action_2.fbx'])

    def test_control_and_shift_boxes_recompute_from_press_selection(self):
        start = QtCore.QPoint(self.tree.header().length() + 30,
                             self.tree.visualItemRect(self.tree.topLevelItem(2)).center().y())
        end = QtCore.QPoint(240, self.tree.visualItemRect(self.tree.topLevelItem(4)).center().y())
        shrink = QtCore.QPoint(240, self.tree.visualItemRect(self.tree.topLevelItem(3)).center().y())
        for modifier, expected, smaller in (
                (QtCore.Qt.ControlModifier, ['Action_3.fbx', 'Action_2.fbx'], ['Action_3.fbx']),
                (QtCore.Qt.ShiftModifier, ['Action_4.fbx', 'Action_3.fbx', 'Action_2.fbx'],
                 ['Action_4.fbx', 'Action_3.fbx'])):
            self.click(2)
            QtTest.QTest.mousePress(self.tree.viewport(), QtCore.Qt.LeftButton, modifier, start)
            self.move(end)
            self.assertEqual(self.selected(), expected)
            self.move(shrink)
            self.assertEqual(self.selected(), smaller)
            self.release(shrink)

    def test_small_box_in_scrolled_long_list_selects_only_covered_rows(self):
        self.tree.clear()
        for i in range(120):
            item = QtWidgets.QTreeWidgetItem(['Action_%03d.fbx' % i, '', ''])
            item.setData(0, QtCore.Qt.UserRole, '/actions/Action_%03d.fbx' % i)
            self.tree.addTopLevelItem(item)
        self.tree.scrollToItem(self.tree.topLevelItem(70), QtWidgets.QAbstractItemView.PositionAtTop)
        self.app.processEvents()
        first, last = self.tree.topLevelItem(72), self.tree.topLevelItem(76)
        start = QtCore.QPoint(self.tree.header().length() + 30, self.tree.visualItemRect(first).center().y())
        end = QtCore.QPoint(240, self.tree.visualItemRect(last).center().y())
        QtTest.QTest.mousePress(self.tree.viewport(), QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, start)
        self.move(end)
        self.assertEqual(self.selected(), ['Action_%03d.fbx' % i for i in range(72, 77)])
        self.release(end)
        self.assertEqual(len(self.selected()), 5)

    def test_box_edge_scrolling_keeps_content_anchor_and_stops_on_cancel(self):
        self.tree.clear()
        for i in range(100):
            item = QtWidgets.QTreeWidgetItem(['Action_%03d.fbx' % i, '', ''])
            item.setData(0, QtCore.Qt.UserRole, '/actions/Action_%03d.fbx' % i)
            self.tree.addTopLevelItem(item)
        self.app.processEvents()
        row_rects = [self.tree.visualItemRect(self.tree.topLevelItem(i)) for i in range(100)]
        start = QtCore.QPoint(self.tree.header().length() + 30, row_rects[3].center().y())
        end = QtCore.QPoint(240, self.tree.viewport().height() + 2)
        QtTest.QTest.mousePress(self.tree.viewport(), QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, start)
        self.move(end)
        self.assertTrue(self.tree._box_scroll_timer.isActive())
        for _ in range(4):
            self.tree._scrollBox()
        offset = self.tree.verticalOffset()
        self.assertGreater(offset, 0)
        box = QtCore.QRect(start, end + QtCore.QPoint(0, offset)).normalized()
        expected = ['Action_%03d.fbx' % i for i, rect in enumerate(row_rects) if rect.intersects(box)]
        self.assertEqual(self.selected(), expected)
        QtTest.QTest.keyClick(self.tree, QtCore.Qt.Key_Escape)
        self.assertFalse(self.tree._box_scroll_timer.isActive())
        self.assertFalse(self.tree._rubber_band.isVisible())
        self.release(end)

    def test_click_or_release_inside_tree_does_not_import(self):
        drops = []
        self.widget.actionFilesDropped.connect(drops.append)
        self.click(1)
        self.assertEqual(drops, [])
        self.begin()
        self.release(QtCore.QPoint(40, 50))
        self.assertEqual(drops, [])

    def test_escape_hide_close_change_asset_and_busy_cancel_without_import(self):
        drops = []
        self.widget.actionFilesDropped.connect(drops.append)
        for cancel in (lambda: QtTest.QTest.keyClick(self.tree, QtCore.Qt.Key_Escape),
                       lambda: self.widget.setLoadBusy(True),
                       self.widget.hide, self.widget._cancel_pending):
            self.widget.setLoadBusy(False)
            self.widget.show()
            self.begin()
            self.assertTrue(self.tree._drag_paths)
            cancel()
            self.release()
            self.assertFalse(self.tree._drag_paths)
        self.begin()
        self.widget.setAsset('')
        self.release()
        self.assertEqual(drops, [])

    def test_preview_and_busy_rows_never_start_drag(self):
        self.begin(0)
        self.assertFalse(self.tree._drag_paths)
        self.release()
        self.widget.setLoadBusy(True)
        self.begin(1)
        self.assertFalse(self.tree._drag_paths)
        self.release()

    def test_close_cancels_active_drag(self):
        drops = []
        self.widget.actionFilesDropped.connect(drops.append)
        self.begin()
        self.assertTrue(self.tree._drag_paths)
        self.widget.close()
        self.release()
        self.assertFalse(self.tree._drag_paths)
        self.assertIsNone(self.tree._drag_label)
        self.assertEqual(drops, [])

    def test_native_dispatch_does_not_replace_release_position_with_focused_path(self):
        native = mock.Mock(return_value='')
        engine = types.SimpleNamespace(CGToolsAssetBridgeLibrary=types.SimpleNamespace(
            drop_fbx_files_at_screen_position=native))
        payload = dict(paths=['//nas/动画/Walk.fbx'], screen_x=-1450, screen_y=670)
        self.assertEqual(drop_action_files(payload, engine), (True, ''))
        native.assert_called_once_with(payload['paths'], -1450, 670)
        native.return_value = 'invalid target'
        self.assertEqual(drop_action_files(payload, engine), (False, 'invalid target'))
        native.side_effect = RuntimeError('native failure')
        self.assertIn('native failure', drop_action_files(payload, engine)[1])
        self.assertFalse(drop_action_files(payload, types.SimpleNamespace())[0])

    def test_release_coordinates_scale_around_destination_monitor_origin(self):
        screen = mock.Mock()
        screen.geometry.return_value = QtCore.QRect(-1920, 0, 1280, 720)
        screen.devicePixelRatio.return_value = 1.5
        with mock.patch.object(QtGui.QGuiApplication, 'screenAt', return_value=screen):
            self.assertEqual(self.tree._nativeScreenPosition(QtCore.QPoint(-1820, 100)),
                             QtCore.QPoint(-1770, 150))


if __name__ == '__main__':
    unittest.main()
