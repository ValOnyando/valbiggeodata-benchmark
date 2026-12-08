import time
import warnings

import dask_geopandas
import geopandas

# Disable warnings
warnings.filterwarnings(
    "ignore", message="Geometry is in a geographic CRS.*", category=UserWarning
)

# Read input, create buffers, store output
start = time.perf_counter()

points = dask_geopandas.from_geopandas(
    geopandas.read_parquet("big_point.parquet"), npartitions=160
)
points["geometry"] = points.geometry.buffer(0.0001)
points.to_parquet("big_point_buffer.parquet")

# Display total time
total_time = time.perf_counter() - start
print(f"Total:  {total_time:.2f} s")
