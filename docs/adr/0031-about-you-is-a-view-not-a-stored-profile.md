# About you is a view, not a stored profile

About you is the one place where a person sees and corrects everything Implicity has learned about them. It stores nothing. The app assembles it by asking the engine, memory and agent modules through their interfaces, and every edit goes back through the module that owns the fact, so a changed setting still passes the arbiter. A stored profile would be the obvious design, and it was rejected because it would be a second copy of what each module already owns, and a second way to change state besides the arbiter.

## Considered options

- **A stored profile record, edited directly.** Rejected: it breaks "each module owns its tables" and "nothing changes except through the arbiter", and the copy would drift from the modules it summarises.
- **A tab inside Settings.** Rejected: three of Settings' five tabs were about the person, not the app. About you is its own registry entry and a full page; Settings keeps app configuration only.
- **One editable document, like a memory file.** Rejected: separate items are what make each fact correctable, and what let each correction reach its owner.

## Consequences

- The page is read through one endpoint in the app module, the only place that knows about every module.
- A new kind of learned thing appears on the page by its owning module exposing it, never by the page storing it.
- The page is called About you. "Profile" stays reserved: a typing profile is the owner's timing statistics, and "profile" is still not a word for State.
