import time
import warnings

import dask_geopandas

# Disable warnings
warnings.filterwarnings(
    "ignore", message="Geometry is in a geographic CRS.*", category=UserWarning
)
warnings.filterwarnings(
    "ignore", message="2GB file size limit reached.*", category=RuntimeWarning
)

# Read input, create buffers, store output
start = time.perf_counter()

points = dask_geopandas.read_file("point.shp", npartitions=16)
points["geometry"] = points.geometry.buffer(0.0001)
points.compute().to_file("point_buffer_dask_geopandas.shp")

# Display total time
total_time = time.perf_counter() - start
print(f"Total:  {total_time:.2f} s")
