# samples/rosbag2_sample

24 s slice (~09:00 → 09:24 sim, replayed at `--speed 60`) of the simulated solar-block streams,
recorded with `ros2 bag record` for offline inspection.

Topics: `/clock` · `/solar/sensors/thermal/TH_01/image` (32FC1 °C 640×512) ·
`/solar/sensors/lidar/LIDAR_01/points` (PointCloud2 x/y/z float32) ·
`/solar/sensors/radar/RADAR_01/detections` · `weather/WX_01/reading` · `inverter/INV_01/telemetry`
(last three: std_msgs/String JSON).

Replay:

    pixi run ros2 bag play samples/rosbag2_sample --clock

Note: ~31 MB of the 35 MB is the 24 thermal frames (float32). Sample only — all streams are
regenerable from `sim_spec` v0.6 + seed.