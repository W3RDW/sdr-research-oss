import Foundation

/// SGP4 for satellites in low orbit (period under 225 minutes), after Vallado's 2006 reference version.
/// Higher orbits need the deep-space terms, which nothing this app tracks uses.
struct Orbit {
    struct Vector { var x, y, z: Double; var length: Double { (x * x + y * y + z * z).squareRoot() } }

    private static let mu = 398600.8, re = 6378.135, j2 = 0.001082616, j3 = -0.00000253881, j4 = -0.00000165597
    private static let xke = 60 / (re * re * re / mu).squareRoot()
    private static let j3oj2 = j3 / j2, x2o3 = 2.0 / 3.0

    let epoch: Date
    private let bstar, inclo, nodeo, ecco, argpo, mo, no: Double
    private let isimp: Bool
    private let con41, x1mth2, x7thm1, cosio, sinio: Double
    private let eta, cc1, cc4, cc5, mdot, argpdot, nodedot, omgcof, xmcof, nodecf: Double
    private let t2cof, xlcof, aycof, delmo, sinmao: Double
    private var d2 = 0.0, d3 = 0.0, d4 = 0.0, t3cof = 0.0, t4cof = 0.0, t5cof = 0.0

    init?(line1: String, line2: String) {
        let a = Array(line1), b = Array(line2)
        guard a.count >= 63, b.count >= 63, a[0] == "1", b[0] == "2" else { return nil }
        func field(_ line: [Character], _ from: Int, _ to: Int) -> Double? {
            Double(String(line[from..<to]).trimmingCharacters(in: .whitespaces))
        }
        guard let year = field(a, 18, 20), let day = field(a, 20, 32), let mantissa = field(a, 54, 59), let power = field(a, 59, 61),
              let inc = field(b, 8, 16), let node = field(b, 17, 25),
              let ecc = Double("0." + String(b[26..<33]).trimmingCharacters(in: .whitespaces)),
              let argp = field(b, 34, 42), let mean = field(b, 43, 51), let revs = field(b, 52, 63), revs > 6.4 else { return nil }
        var start = DateComponents()
        start.year = Int(year) + (year < 57 ? 2000 : 1900)
        start.month = 1
        start.day = 1
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        guard let newYear = calendar.date(from: start) else { return nil }
        epoch = newYear.addingTimeInterval((day - 1) * 86_400)

        let rad = Double.pi / 180
        bstar = (a[53] == "-" ? -1 : 1) * mantissa * 1e-5 * pow(10, power)
        inclo = inc * rad; nodeo = node * rad; ecco = ecc; argpo = argp * rad; mo = mean * rad
        let kozai = revs * 2 * .pi / 1440

        let j2 = Self.j2, j4 = Self.j4, xke = Self.xke, re = Self.re
        let omeosq = 1 - ecco * ecco, rteosq = omeosq.squareRoot()
        cosio = cos(inclo); sinio = sin(inclo)
        let c2 = cosio * cosio, c4 = c2 * c2
        let ak = pow(xke / kozai, Self.x2o3)
        let d1 = 0.75 * j2 * (3 * c2 - 1) / (rteosq * omeosq)
        var del = d1 / (ak * ak)
        let adel = ak * (1 - del * del - del * (1 / 3.0 + 134 * del * del / 81))
        del = d1 / (adel * adel)
        no = kozai / (1 + del)
        let ao = pow(xke / no, Self.x2o3)
        let po = ao * omeosq, con42 = 1 - 5 * c2
        con41 = -con42 - 2 * c2
        x1mth2 = 1 - c2
        x7thm1 = 7 * c2 - 1
        let rp = ao * (1 - ecco)
        isimp = rp < 220 / re + 1

        var sfour = 78 / re + 1, qzms24 = pow((120 - 78) / re, 4)
        let perigee = (rp - 1) * re
        if perigee < 156 {
            let low = perigee < 98 ? 20 : perigee - 78
            qzms24 = pow((120 - low) / re, 4)
            sfour = low / re + 1
        }
        let pinvsq = 1 / (po * po), tsi = 1 / (ao - sfour)
        eta = ao * ecco * tsi
        let etasq = eta * eta, eeta = ecco * eta, psisq = abs(1 - etasq)
        let coef = qzms24 * pow(tsi, 4), coef1 = coef / pow(psisq, 3.5)
        let cc2a = ao * (1 + 1.5 * etasq + eeta * (4 + etasq))
        let cc2b = 0.375 * j2 * tsi / psisq * con41 * (8 + 3 * etasq * (8 + etasq))
        cc1 = bstar * coef1 * no * (cc2a + cc2b)
        let cc3 = ecco > 1e-4 ? -2 * coef * tsi * Self.j3oj2 * no * sinio / ecco : 0
        let cc4a = eta * (2 + 0.5 * etasq) + ecco * (0.5 + 2 * etasq)
        let cc4b = -3 * con41 * (1 - 2 * eeta + etasq * (1.5 - 0.5 * eeta))
        let cc4c = 0.75 * x1mth2 * (2 * etasq - eeta * (1 + etasq)) * cos(2 * argpo)
        cc4 = 2 * no * coef1 * ao * omeosq * (cc4a - j2 * tsi / (ao * psisq) * (cc4b + cc4c))
        cc5 = 2 * coef1 * ao * omeosq * (1 + 2.75 * (etasq + eeta) + eeta * etasq)
        let temp1 = 1.5 * j2 * pinvsq * no, temp2 = 0.5 * temp1 * j2 * pinvsq, temp3 = -0.46875 * j4 * pinvsq * pinvsq * no
        mdot = no + 0.5 * temp1 * rteosq * con41 + 0.0625 * temp2 * rteosq * (13 - 78 * c2 + 137 * c4)
        argpdot = -0.5 * temp1 * con42 + 0.0625 * temp2 * (7 - 114 * c2 + 395 * c4) + temp3 * (3 - 36 * c2 + 49 * c4)
        let xhdot1 = -temp1 * cosio
        nodedot = xhdot1 + (0.5 * temp2 * (4 - 19 * c2) + 2 * temp3 * (3 - 7 * c2)) * cosio
        omgcof = bstar * cc3 * cos(argpo)
        xmcof = ecco > 1e-4 ? -Self.x2o3 * coef * bstar / eeta : 0
        nodecf = 3.5 * omeosq * xhdot1 * cc1
        t2cof = 1.5 * cc1
        xlcof = -0.25 * Self.j3oj2 * sinio * (3 + 5 * cosio) / max(1 + cosio, 1.5e-12)
        aycof = -0.5 * Self.j3oj2 * sinio
        delmo = pow(1 + eta * cos(mo), 3)
        sinmao = sin(mo)
        if !isimp {
            let sq = cc1 * cc1
            d2 = 4 * ao * tsi * sq
            let temp = d2 * tsi * cc1 / 3
            d3 = (17 * ao + sfour) * temp
            d4 = 0.5 * temp * ao * tsi * (221 * ao + 31 * sfour) * cc1
            t3cof = d2 + 2 * sq
            t4cof = 0.25 * (3 * d3 + cc1 * (12 * d2 + 10 * sq))
            t5cof = 0.2 * (3 * d4 + 12 * cc1 * d3 + 6 * d2 * d2 + 15 * sq * (2 * d2 + sq))
        }
    }

    /// Position (km) and velocity (km/s) in the TEME frame.
    func state(at date: Date) -> (position: Vector, velocity: Vector)? {
        let t = date.timeIntervalSince(epoch) / 60, t2 = t * t, xke = Self.xke, j2 = Self.j2
        let xmdf = mo + mdot * t
        var argpm = argpo + argpdot * t, mm = xmdf
        var nodem = nodeo + nodedot * t + nodecf * t2
        var tempa = 1 - cc1 * t, tempe = bstar * cc4 * t, templ = t2cof * t2
        if !isimp {
            let temp = omgcof * t + xmcof * (pow(1 + eta * cos(xmdf), 3) - delmo)
            mm = xmdf + temp
            argpm -= temp
            let t3 = t2 * t, t4 = t3 * t
            tempa -= d2 * t2 + d3 * t3 + d4 * t4
            tempe += bstar * cc5 * (sin(mm) - sinmao)
            templ += t3cof * t3 + t4 * (t4cof + t * t5cof)
        }
        let am = pow(xke / no, Self.x2o3) * tempa * tempa
        guard am > 0.95 else { return nil } // decayed
        let nm = xke / pow(am, 1.5), em = max(ecco - tempe, 1e-6)
        guard em < 1 else { return nil }
        mm += no * templ
        let turn = 2 * Double.pi
        var xlm = mm + argpm + nodem
        nodem = nodem.truncatingRemainder(dividingBy: turn)
        argpm = argpm.truncatingRemainder(dividingBy: turn)
        xlm = xlm.truncatingRemainder(dividingBy: turn)
        mm = (xlm - argpm - nodem).truncatingRemainder(dividingBy: turn)

        let axnl = em * cos(argpm)
        var temp = 1 / (am * (1 - em * em))
        let aynl = em * sin(argpm) + temp * aycof
        let u = (mm + argpm + temp * xlcof * axnl).truncatingRemainder(dividingBy: turn)
        var eo1 = u, sineo1 = 0.0, coseo1 = 0.0
        for _ in 0..<10 {
            sineo1 = sin(eo1); coseo1 = cos(eo1)
            let step = (u - aynl * coseo1 + axnl * sineo1 - eo1) / (1 - coseo1 * axnl - sineo1 * aynl)
            eo1 += min(max(step, -0.95), 0.95)
            if abs(step) < 1e-12 { break }
        }
        let ecose = axnl * coseo1 + aynl * sineo1, esine = axnl * sineo1 - aynl * coseo1
        let el2 = axnl * axnl + aynl * aynl, pl = am * (1 - el2)
        guard pl > 0 else { return nil }
        let rl = am * (1 - ecose), rdotl = am.squareRoot() * esine / rl, rvdotl = pl.squareRoot() / rl
        let betal = (1 - el2).squareRoot()
        temp = esine / (1 + betal)
        let sinu = am / rl * (sineo1 - aynl - axnl * temp), cosu = am / rl * (coseo1 - axnl + aynl * temp)
        let sin2u = 2 * cosu * sinu, cos2u = 1 - 2 * sinu * sinu
        let temp1 = 0.5 * j2 / pl, temp2 = temp1 / pl
        let mrt = rl * (1 - 1.5 * temp2 * betal * con41) + 0.5 * temp1 * x1mth2 * cos2u
        guard mrt >= 1 else { return nil }
        let su = atan2(sinu, cosu) - 0.25 * temp2 * x7thm1 * sin2u
        let xnode = nodem + 1.5 * temp2 * cosio * sin2u
        let xinc = inclo + 1.5 * temp2 * cosio * sinio * cos2u
        let mvt = rdotl - nm * temp1 * x1mth2 * sin2u / xke
        let rvdot = rvdotl + nm * temp1 * (x1mth2 * cos2u + 1.5 * con41) / xke
        let xmx = -sin(xnode) * cos(xinc), xmy = cos(xnode) * cos(xinc)
        let ux = xmx * sin(su) + cos(xnode) * cos(su), uy = xmy * sin(su) + sin(xnode) * cos(su), uz = sin(xinc) * sin(su)
        let vx = xmx * cos(su) - cos(xnode) * sin(su), vy = xmy * cos(su) - sin(xnode) * sin(su), vz = sin(xinc) * cos(su)
        let r = mrt * Self.re, kms = Self.re * xke / 60
        return (Vector(x: r * ux, y: r * uy, z: r * uz),
                Vector(x: kms * (mvt * ux + rvdot * vx), y: kms * (mvt * uy + rvdot * vy), z: kms * (mvt * uz + rvdot * vz)))
    }

    // MARK: Ground and sky positions

    static func siderealAngle(_ date: Date) -> Double {
        let ut1 = (date.timeIntervalSince1970 / 86_400 + 2_440_587.5 - 2_451_545) / 36_525
        let seconds = 67_310.54841 + (876_600 * 3600 + 8_640_184.812866) * ut1 + 0.093104 * ut1 * ut1 - 6.2e-6 * ut1 * ut1 * ut1
        let angle = (seconds * .pi / 43_200).truncatingRemainder(dividingBy: 2 * .pi)
        return angle < 0 ? angle + 2 * .pi : angle
    }

    /// Rotates from the inertial frame to one fixed to the Earth.
    private func fixed(at date: Date) -> (position: Vector, velocity: Vector)? {
        guard let (p, v) = state(at: date) else { return nil }
        let g = Self.siderealAngle(date), c = cos(g), s = sin(g), spin = 7.29211514670698e-5
        let x = c * p.x + s * p.y, y = -s * p.x + c * p.y
        return (Vector(x: x, y: y, z: p.z),
                Vector(x: c * v.x + s * v.y + spin * y, y: -s * v.x + c * v.y - spin * x, z: v.z))
    }

    struct Ground { var latitude, longitude, altitude: Double }

    func ground(at date: Date) -> Ground? {
        guard let p = fixed(at: date)?.position else { return nil }
        let a = 6378.137, e2 = 0.00669437999014, flat = (p.x * p.x + p.y * p.y).squareRoot()
        var lat = atan2(p.z, flat), c = 1.0
        for _ in 0..<6 {
            c = 1 / (1 - e2 * sin(lat) * sin(lat)).squareRoot()
            lat = atan2(p.z + a * c * e2 * sin(lat), flat)
        }
        return Ground(latitude: lat * 180 / .pi, longitude: atan2(p.y, p.x) * 180 / .pi, altitude: flat / cos(lat) - a * c)
    }

    /// The path over the ground, split where it crosses the date line.
    func groundPath(from start: Date, to end: Date, steps: Int) -> [[Ground]] {
        Self.split((0...steps).compactMap { ground(at: start.addingTimeInterval(end.timeIntervalSince(start) * Double($0) / Double(steps))) })
    }

    /// Where a satellite this high (km) is just on the horizon as seen from a place, every 3 degrees around it.
    /// On a flat map this is an egg shape rather than a circle.
    static func horizon(latitude: Double, longitude: Double, altitude: Double) -> [Ground] {
        let reach = acos(6371 / (6371 + max(altitude, 0))), lat = latitude * .pi / 180
        return stride(from: 0.0, through: 360, by: 3).map { bearing in
            let b = bearing * .pi / 180
            let there = asin(sin(lat) * cos(reach) + cos(lat) * sin(reach) * cos(b))
            let turn = atan2(sin(b) * sin(reach) * cos(lat), cos(reach) - sin(lat) * sin(there))
            return Ground(latitude: there * 180 / .pi, longitude: remainder(longitude + turn * 180 / .pi, 360), altitude: 0)
        }
    }

    private static func split(_ path: [Ground]) -> [[Ground]] {
        var lines: [[Ground]] = [[]]
        for spot in path {
            if let last = lines[lines.count - 1].last, abs(last.longitude - spot.longitude) > 180 { lines.append([]) }
            lines[lines.count - 1].append(spot)
        }
        return lines.filter { $0.count > 1 }
    }

    /// The edge of the area a station can see during a pass.
    func horizon(during pass: Pass, latitude: Double, longitude: Double) -> [[Ground]] {
        Self.split(Self.horizon(latitude: latitude, longitude: longitude, altitude: ground(at: pass.peak)?.altitude ?? 400))
    }

    struct Sky { var azimuth, elevation, range, rangeRate: Double }

    func sky(at date: Date, latitude: Double, longitude: Double) -> Sky? {
        guard let (p, v) = fixed(at: date) else { return nil }
        let lat = latitude * .pi / 180, lon = longitude * .pi / 180
        let c = 6378.137 / (1 - 0.00669437999014 * sin(lat) * sin(lat)).squareRoot()
        let dx = p.x - c * cos(lat) * cos(lon), dy = p.y - c * cos(lat) * sin(lon), dz = p.z - c * (1 - 0.00669437999014) * sin(lat)
        let east = -sin(lon) * dx + cos(lon) * dy
        let north = -sin(lat) * cos(lon) * dx - sin(lat) * sin(lon) * dy + cos(lat) * dz
        let up = cos(lat) * cos(lon) * dx + cos(lat) * sin(lon) * dy + sin(lat) * dz
        let range = (dx * dx + dy * dy + dz * dz).squareRoot()
        var azimuth = atan2(east, north) * 180 / .pi
        if azimuth < 0 { azimuth += 360 }
        return Sky(azimuth: azimuth, elevation: asin(up / range) * 180 / .pi, range: range,
                   rangeRate: (dx * v.x + dy * v.y + dz * v.z) / range)
    }

    struct Pass: Identifiable, Hashable {
        struct Point: Hashable { let time: Date; let azimuth, elevation: Double }
        let satellite: String
        let rise, peak, set: Date
        let points: [Point]
        var maxElevation: Double { points.map(\.elevation).max() ?? 0 }
        var id: String { "\(satellite)-\(Int(rise.timeIntervalSince1970))" }
    }

    /// Every time the satellite climbs above the horizon and reaches `minimum` degrees.
    func passes(named name: String, latitude: Double, longitude: Double, from start: Date, hours: Double, minimum: Double) -> [Pass] {
        func elevation(_ date: Date) -> Double? { sky(at: date, latitude: latitude, longitude: longitude)?.elevation }
        func crossing(_ low: Date, _ high: Date, rising: Bool) -> Date {
            var low = low, high = high
            for _ in 0..<12 {
                let middle = low.addingTimeInterval(high.timeIntervalSince(low) / 2)
                if ((elevation(middle) ?? -90) > 0) == rising { high = middle } else { low = middle }
            }
            return high
        }
        var passes: [Pass] = [], time = start, rise: Date?
        let end = start.addingTimeInterval(hours * 3600), step = 30.0
        var above = false
        // A pass already in progress counts from when it began.
        if (elevation(start) ?? -90) > 0 {
            while (elevation(time) ?? -90) > 0, start.timeIntervalSince(time) < 3600 { time -= step }
        }
        while time < end || above {
            guard let now = elevation(time) else { break }
            if now > 0, !above { above = true; rise = crossing(time.addingTimeInterval(-step), time, rising: true) }
            else if now <= 0, above {
                above = false
                let set = crossing(time.addingTimeInterval(-step), time, rising: false)
                if let rise, set > start {
                    let length = set.timeIntervalSince(rise)
                    let points = (0...40).compactMap { i -> Pass.Point? in
                        let at = rise.addingTimeInterval(length * Double(i) / 40)
                        return sky(at: at, latitude: latitude, longitude: longitude).map { .init(time: at, azimuth: $0.azimuth, elevation: max(0, $0.elevation)) }
                    }
                    if let top = points.max(by: { $0.elevation < $1.elevation }), top.elevation >= minimum {
                        passes.append(Pass(satellite: name, rise: rise, peak: top.time, set: set, points: points))
                    }
                }
            }
            time += step
            if time > end.addingTimeInterval(7200) { break }
        }
        return passes
    }
}
