-- CSP car state is 0-based. Publish a local snapshot, independent of the focused car.
local capacity = 131072
local page = ac.writeMemoryMappedFile('AcTools.CSP.Limited.ACTiming.v1', {
  ac.StructItem.explicit(),
  sequence = ac.StructItem.uint32(),
  payload = ac.StructItem.string(capacity)
})
local elapsed, count = 1, 0

local function gap(index, reference)
  if reference == nil or index == reference then return nil end
  local seconds = ac.getGapBetweenCars(index, reference)
  if seconds and seconds >= 0 and seconds < 86400 then
    return math.floor(seconds * 1000 + 0.5)
  end
end

local function splits(values)
  local result = {}
  for s = 0, #values - 1 do result[s + 1] = values[s] end
  return result
end

function script.update(dt)
  elapsed = elapsed + dt
  if elapsed < 0.2 then return end
  elapsed = 0
  local sim = ac.getSim()
  local drivers, positions = {}, {}
  for i = 0, sim.carsCount - 1 do
    local c = ac.getCar(i)
    if c and (c.isConnected or c.isRetired) then
      local row = {
        id = i, driver = ac.getDriverName(i), car = ac.getCarName(i),
        tyre = ac.getTyresLongName(i, -1, false), short = ac.getTyresName(i),
        position = c.racePosition, laps = c.lapCount, last = c.previousLapTimeMs,
        best = c.bestLapTimeMs, valid = c.isLastLapValid,
        current = splits(c.currentSplits), sectors = splits(c.lastSplits),
        records = splits(c.bestSplits),
        state = c.isRetired and 'retired' or (c.isInPit or c.isInPitlane) and 'pit' or 'track'
      }
      if c.physicsAvailable then row.current_valid = c.isLapValid end
      drivers[#drivers + 1] = row
      if c.racePosition > 0 then positions[c.racePosition] = i end
    end
  end
  if sim.raceSessionType == ac.SessionType.Race then
    for _, row in ipairs(drivers) do
      if row.position > 1 and row.state ~= 'retired' then
        row.gap = gap(row.id, positions[1])
        row.interval = gap(row.id, positions[row.position - 1])
      end
    end
  end
  local data = JSON.stringify({
    timestamp = os.time(), session = sim.raceSessionType - 1, track = ac.getTrackID(),
    layout = ac.getTrackLayout(), sectors = #sim.lapSplits, drivers = drivers
  })
  -- Odd sequence numbers mark writes in progress.
  local nextSequence = page.sequence + 2 - page.sequence % 2
  page.sequence = nextSequence - 1
  page.payload = #data < capacity and data or ''
  page.sequence = nextSequence
  count = #data < capacity and #drivers or 0
end

function script.windowMain()
  ui.text('AC Telemetry  |  Tiempos')
  ui.text('Pilotos: ' .. count)
end
