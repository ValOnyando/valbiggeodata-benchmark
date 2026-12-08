import time
import warnings

import geopandas

# Disable warnings
warnings.filterwarnings(
    "ignore", message="Geometry is in a geographic CRS.*", category=UserWarning
)
warnings.filterwarnings(
    "ignore", message="2GB file size limit reached.*", category=RuntimeWarning
)

# Read input
start = time.perf_counter()

points = geopandas.read_file("point.shp")

read_time = time.perf_counter() - start
print(f"Read:   {read_time:.2f} s")

# Create buffers
start = time.perf_counter()

points["geometry"] = points.geometry.buffer(0.0001)

buffer_time = time.perf_counter() - start
print(f"Buffer: {buffer_time:.2f} s")

# Write output
start = time.perf_counter()

points.to_file("point_buffer_geopandas.shp")

write_time = time.perf_counter() - start
print(f"Write:  {write_time:.2f} s")

# Display total time
print(f"Total:  {read_time + buffer_time + write_time:.2f} s")
