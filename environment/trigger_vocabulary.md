# Framework-Specific GUI Trigger Vocabulary

APP2CLI does not discover targets from operation-name keywords such as
`merge`, `crop`, or `delete`. Before observing migration outcomes, it
freezes framework-specific constructs that register GUI entry points and bind
them to handlers.

| Framework | Application units | Representative trigger constructs |
|---|---|---|
| Qt / QML | Krita, OBS Studio, FreeCAD, MuseScore, Shotcut | `QAction`, `QObject::connect`, QML `onClicked`, `onTriggered`, menus and shortcuts |
| wxWidgets | Audacity | `EVT_*`, `Bind(wxEVT_*)`, menus and shortcuts |
| GTK/GIMP actions | GIMP | `Gimp*ActionEntry`, `gimp_action_group_add_*_actions`, `*_cmd_callback` |
| Godot Editor | Godot 4 | `ED_SHORTCUT`, `ED_IS_SHORTCUT`, signal `connect`, menu-item registration |
| UNO / LibreOffice UITest | Writer, Calc, Impress | `.uno:*`, command dispatches, control and dialog actions |

These patterns only produce candidates. A candidate is retained as an
intent-level GUI functionality only when the trigger--handler--effect path
provides typed inputs, one coherent application-level change boundary, and an
independently observable effect.
