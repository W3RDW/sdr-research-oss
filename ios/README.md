# SDR for iPhone and iPad

A SwiftUI app for your sdr-research-oss server: hear what the radios record, live or later. It works
with any server you can reach, and you can add several and switch between them.

- **Live**: new transmissions as they arrive, with a scanner that keeps playing when the phone is locked.
- **Recordings**: search, filters, transcripts, waveform player, tags, sharing.
- **Map** and **Spectrum**: repeaters, aircraft, APRS, ships and satellite passes; signals the radios hear now.
- **More**: satellite passes (worked out on the device), propagation, FT8/WSPR, weather, SSTV, callsign
  lookup, activity, logbook, alerts, station status.

Each server has an "Allow changes" switch, off at first. While it is off the app only ever reads.
Sign-in details (Cloudflare Access service token, bearer token, name and password) are kept in the Keychain.

## Build

    open ios/SDR.xcodeproj

To run it on a device, put your own team and bundle ID in `Config/Local.xcconfig` (git ignores it), and
optionally a server for the first screen to offer:

    DEVELOPMENT_TEAM = ABCDE12345
    APP_BUNDLE_ID = com.example.sdr
    DEFAULT_SERVER = sdr.example.com

The project file is made from `project.yml`; after changing that, run `xcodegen generate`.

Needs iOS 18 or later. Nothing else to install: there are no third-party packages.

## Tests

    TEST_RUNNER_SDR_SERVER=https://your.server Tools/uitest.sh live SDRUITests/SDRUITests/testLiveAndPlayback

runs UI tests on the simulator whose ID is in `build/udid` and puts a screenshot of each screen in
`build/shots/`. They read from a real server; `SDRTests` needs none.
