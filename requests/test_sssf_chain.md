Add a `__version__ = "0.1.0"` constant to the top-level `bench/__init__.py` file, and print it when running `python -c "import bench; print(bench.__version__)"`.

Where: bench/__init__.py
Done means: `python -c "import bench; assert hasattr(bench, '__version__')"` succeeds.
Out of scope: any other module changes, version bumping logic, changelog updates.
