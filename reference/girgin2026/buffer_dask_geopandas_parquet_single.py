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
    geopandas.read_parquet("point.parquet"), npartitions=16
)
points["geometry"] = points.geometry.buffer(0.0001)
points.compute().to_parquet("point_buffer_dask_geopandas.parquet")

# Display total time
total_time = time.perf_counter() - start
print(f"Total:  {total_time:.2f} s")
