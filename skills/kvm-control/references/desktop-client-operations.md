# Desktop Client Operations (Legacy GUI Without Accessibility Trees)

When controlling remote Windows or Linux desktop applications over KVM or VNC video streams, you have pixels and OCR boxes rather than DOM or UIA trees. Follow these field-proven rules to avoid wasted turns and misclicks:

## 1. Distinguish "Unsupported Control Interaction" vs. "Coordinate Offset"

Never repeat an unresponsive click at the same spot more than twice:
1. Observe full screen OCR to verify exact row and column alignment.
2. Verify right-click delivery on a neutral OS area (such as an empty taskbar spot) before assuming right-click is broken—many legacy grids simply have no context menu.
3. Try alternative interactions once each: single-click -> double-click -> double-click the ID/key column instead of the label column -> keyboard navigation (`Tab` / `Enter`).

## 2. Dense Tables & Data Grids

- Row heights in desktop enterprise software are often ~26–30 px, placing the header row just pixels above row 1. Clicking the header triggers column sorting instead of opening a record! Always compute `y` from the specific cell's OCR bounding box (`kvm_click_text` within a row's `[left, top, right, bottom]` crop).
- Record opening is frequently bound to an identifier column rather than a name/title column.
- For auto-refreshing lists, scope `guard_region` tightly around the target cell plus its column header rather than the entire table so unrelated row updates do not trip the change guard.

## 3. Collapsible Navigation Trees & Background Modals

- Left-hand navigation trees typically expand on single-click and open views on double-click. Scroll trees to the bottom and re-observe (scrolling invalidates all previous `y` coordinates) before concluding an entry is absent.
- Newly opened views may appear as an in-window tab, a modal dialog, or a separate window behind the active window—check the OS taskbar strip when an action appears to produce no visual change.
- Inline expandable rows shift every subsequent row downward; always re-observe after expanding or collapsing a row.
