# connections/

The repush script no longer reads database passwords from this folder. Configure its
Oracle and FlowOne connection settings in the project's protected `.env` file instead.

This folder remains ignored by git so any legacy password files already present are
not accidentally committed. They are no longer used by the script.
