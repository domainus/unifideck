-- Thin Millennium v3 Lua backend bridging Unifideck's frontend to the local
-- Python RPC daemon (unifideck-daemon, running the exact Decky main.Plugin).

local fs = require("fs")
local http = require("http")
local json = require("json")
local logger = require("logger")
local millennium = require("millennium")
local utils = require("utils")

local cached_info = nil

local function daemon_info_path()
    local override = utils.getenv("UNIFIDECK_DAEMON_INFO")
    if override and override ~= "" then
        return override
    end
    local runtime_dir = utils.getenv("DECKY_PLUGIN_RUNTIME_DIR")
    if runtime_dir and runtime_dir ~= "" then
        return fs.join(runtime_dir, "daemon.json")
    end
    local home = utils.getenv("HOME") or ""
    return fs.join(home, ".local", "share", "unifideck", "daemon.json")
end

local function load_daemon_info(force_refresh)
    if cached_info and not force_refresh then
        return cached_info, nil
    end

    local path = daemon_info_path()
    if not fs.exists(path) then
        cached_info = nil
        return nil, "Unifideck daemon is not running (missing " .. path .. ")"
    end

    local raw = utils.read_file(path)
    if not raw or raw == "" then
        cached_info = nil
        return nil, "Failed to read " .. path
    end

    local ok, parsed = pcall(json.decode, raw)
    if not ok or type(parsed) ~= "table" or not parsed.url or not parsed.token then
        cached_info = nil
        return nil, "Invalid daemon.json at " .. path
    end

    cached_info = parsed
    return parsed, nil
end

local function forward_post(endpoint, payload_json, timeout_secs)
    local info, err = load_daemon_info(false)
    if not info then
        return json.encode({ success = false, error = err, data = nil })
    end

    local body = type(payload_json) == "string" and payload_json or "{}"
    local opts = {
        headers = {
            ["Content-Type"] = "application/json",
            ["X-Unifideck-Token"] = info.token,
        },
        timeout = timeout_secs or 300,
    }

    local resp, req_err = http.post(info.url .. endpoint, body, opts)

    -- Retry once after refreshing daemon.json in case the daemon restarted on
    -- a new ephemeral port or rotated its auth token.
    if not resp or resp.status == 0 or resp.status == 401 then
        local refreshed, refresh_err = load_daemon_info(true)
        if not refreshed then
            local msg = refresh_err or req_err or "Unifideck daemon unreachable"
            return json.encode({ success = false, error = msg, data = nil })
        end
        opts.headers["X-Unifideck-Token"] = refreshed.token
        resp, req_err = http.post(refreshed.url .. endpoint, body, opts)
    end

    if not resp then
        return json.encode({
            success = false,
            error = "Unifideck daemon request failed: " .. tostring(req_err),
            data = nil,
        })
    end

    if type(resp.body) == "string" and resp.body ~= "" then
        return resp.body
    end

    return json.encode({
        success = false,
        error = "Empty response from Unifideck daemon (HTTP " .. tostring(resp.status) .. ")",
        data = nil,
    })
end

--- Return daemon loopback URL & bearer token so the frontend can use direct
--- concurrent loopback fetch (falling back to Lua rpc_call if blocked by CSP).
function get_daemon_info()
    local info, err = load_daemon_info(true)
    if not info then
        return json.encode({ ok = false, error = err })
    end
    return json.encode({
        ok = true,
        url = info.url,
        token = info.token,
        pid = info.pid,
        version = info.version,
    })
end

--- Proxy a Decky-compatible RPC call {"method": "...", "args": [...]} to the
--- local Python daemon over loopback HTTP.
function rpc_call(payload_json)
    return forward_post("/rpc", payload_json, 300)
end

--- Proxy a directory listing request for the Millennium file picker shim.
function fs_list(payload_json)
    return forward_post("/fs/list", payload_json, 30)
end

--- Launch a Desktop auth/storefront browser window directly via the daemon.
function auth_launch(payload_json)
    return forward_post("/auth/launch", payload_json, 30)
end

--- Health-check the local Python daemon.
function health_check()
    local info, err = load_daemon_info(true)
    if not info then
        return json.encode({ ok = false, error = err })
    end
    local resp, req_err = http.get(info.url .. "/health", { timeout = 5 })
    if not resp then
        return json.encode({ ok = false, error = tostring(req_err) })
    end
    return resp.body or json.encode({ ok = resp.status == 200 })
end

local function on_load()
    logger:info("Unifideck Millennium bridge loaded (Millennium " .. tostring(millennium.version()) .. ")")
    local info, err = load_daemon_info(true)
    if info then
        logger:info("Unifideck daemon discovered at " .. tostring(info.url))
    else
        logger:warn("Unifideck daemon not yet reachable: " .. tostring(err))
    end
    millennium.ready()
end

local function on_frontend_loaded()
    logger:info("Unifideck Millennium frontend initialized")
end

local function on_unload()
    cached_info = nil
    logger:info("Unifideck Millennium bridge unloaded")
end

return {
    on_load = on_load,
    on_frontend_loaded = on_frontend_loaded,
    on_unload = on_unload,
}
