# Engine React package

`@implicity/engine-react` exports a token-styled `ChangeNotice` and the
headless `useChangeNotice` hook it uses. The hook provides Keep and Undo
callbacks. It calls `onShown` once when at least half the notice is visible
in a visible document; Keep stays disabled until the host confirms that call.
If confirmation fails, reload to retry. The host supplies the callbacks that
call its State API. The package does not import the app's ChangeNotice
skeleton: that skeleton depends on app capture and UI modules, so this small
component keeps the browser package liftable. Hosts provide the shared design
tokens.
