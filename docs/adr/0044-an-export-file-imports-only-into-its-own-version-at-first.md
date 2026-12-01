# An export file imports only into its own version at first

The export file records the version it came from. At first, import accepts only a file from the same version and refuses any other with a clear message. Importing an older file into a newer version, by loading it in its old shape and running the normal migrations forward, is wanted and belongs to the first update after export exists, because that is the first time anyone upgrades. A file from a newer version than the install will always be refused.
