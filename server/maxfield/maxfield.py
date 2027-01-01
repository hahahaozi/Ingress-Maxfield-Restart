#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Ingress Maxfield - maxfield.py

GNU Public License
http://www.gnu.org/licenses/
Copyright(C) 2020 by
Trey Wenger; tvwenger@gmail.com

Maxfield is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

Maxfield is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with Maxfield.  If not, see <http://www.gnu.org/licenses/>.

Original concept by jpeterbaker
January 2020 - A complete re-write of original Ingress Maxfield.
"""

import re
import time
from urllib.parse import unquote

from .plan import Plan
from .results import Results

__version__ = '5.12.1'

# Matches the pll=lat,lon portion of an Intel URL, whether or not it is
# the last query parameter, and with either a literal or percent-encoded
# comma.  Also accepts a bare "pll=lat,lon" field without a URL.
_PLL_RE = re.compile(
    r'(?:^|[?&;])pll=\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)',
    re.IGNORECASE)
# Matches a bare "lat,lon" coordinate field (e.g. "Portal;12.34,56.78").
_LL_RE = re.compile(
    r'^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$')


class PortalParseError(ValueError):
    """Raised when a portal line cannot be parsed."""

    def __init__(self, lineno, name, message):
        self.lineno = lineno
        self.portal_name = name
        if lineno is None:
            full = "portal {0}：{1}".format(name, message)
        else:
            full = "第 {0} 行（portal {1}）：{2}".format(
                lineno, name, message)
        super(PortalParseError, self).__init__(full)


def _clean_line(raw):
    """Strip comments and whitespace from one raw line."""
    line = raw.strip()
    if not line or line.startswith('#'):
        return ''
    line = line.split('#')[0].strip()
    return line


def parse_portal_lines(lines, portal_list_name='portal list'):
    """
    Parse an iterable of raw portal-list lines.

    Supported line format::

        Name ; <Intel URL or "lat,lon"> ; [keys] ; [SBUL] ; [MK] ; ...

    - The Intel URL may contain other query parameters after ``pll``
      (e.g. ``?pll=12.34,56.78&z=18``); only the ``pll=lat,lon`` pair is
      used.
    - ``keys`` is a non-negative integer.  ``sbul`` (any case) marks a
      portal that will be deployed with two SBULs.
    - Empty fields and the literal ``undefined`` are ignored.
    - Duplicate coordinates are skipped with a warning.

    Inputs:
      lines :: iterable of strings
        The raw lines of a portal file.
      portal_list_name :: string
        Used in warning messages.

    Returns: portals, warnings
      portals :: list of dictionaries
        Each dict has keys ``name``, ``lon``, ``lat``, ``keys``,
        ``sbul``, ``more_keys``.
      warnings :: list of strings
        Non-fatal issues that were found while parsing.

    Raises:
      PortalParseError :: if a line is malformed
    """
    portals = []
    warnings = []
    seen = {}
    for lineno, raw in enumerate(lines, start=1):
        line = _clean_line(raw)
        if not line:
            continue
        #
        # A line that is only a coordinate / Intel URL (no ";" at all)
        # does not carry a portal name; accept it and use a generic
        # name later.  This matches what people copy straight out of
        # Intel / portal exports.
        #
        if ';' not in line and (
                _PLL_RE.search(unquote(line)) is not None or
                _LL_RE.match(unquote(line)) is not None):
            parts = ['', line]
        else:
            parts = line.split(';')
        name = parts[0].strip()
        lon = None
        lat = None
        keys = 0
        keys_seen = False
        sbul = False
        sbul_seen = False
        more_keys = False
        more_keys_seen = False
        for part in parts[1:]:
            part = part.strip()
            if not part or part.lower() == 'undefined':
                continue
            #
            # Intel URL (or bare pll=lat,lon).  Percent-decode first so
            # that pll=12.3%2C45.6 works as well.
            #
            pll = _PLL_RE.search(unquote(part))
            if pll is not None:
                if lon is not None:
                    raise PortalParseError(
                        lineno, name,
                        '包含多个坐标 / Intel URL')
                lat = float(pll.group(1))
                lon = float(pll.group(2))
                continue
            #
            # Bare "lat,lon" coordinates
            #
            ll = _LL_RE.match(part)
            if ll is not None:
                if lon is not None:
                    raise PortalParseError(
                        lineno, name,
                        '包含多个坐标 / Intel URL')
                lat = float(ll.group(1))
                lon = float(ll.group(2))
                continue
            #
            # Number of keys
            #
            # The web UI hint and preview parser write "keys=N" or "keysN";
            # also keep accepting the bare integer used by CSV import and
            # older portal files.
            #
            key_match = re.fullmatch(
                r'keys\s*=\s*(\d+)|keys(\d+)', part, re.IGNORECASE)
            if key_match is not None:
                if keys_seen:
                    raise PortalParseError(
                        lineno, name, '包含多个 keys 数量条目')
                keys = int(key_match.group(1) or key_match.group(2))
                keys_seen = True
                continue
            if re.fullmatch(r'\d+', part):
                if keys_seen:
                    raise PortalParseError(
                        lineno, name, '包含多个 keys 数量条目')
                keys = int(part)
                keys_seen = True
                continue
            #
            # SBUL flag
            #
            if part.lower() == 'sbul':
                if sbul_seen:
                    raise PortalParseError(
                        lineno, name, '包含多个 SBUL 条目')
                sbul = True
                sbul_seen = True
                continue
            #
            # MoreKeys flag (the portal is a shared / abundant-key hub)
            #
            if part.lower() in ('mk', 'more_keys', 'morekeys'):
                if more_keys_seen:
                    raise PortalParseError(
                        lineno, name, '包含多个 MoreKeys 条目')
                more_keys = True
                more_keys_seen = True
                continue
            raise PortalParseError(
                lineno, name,
                '格式不正确；未知属性：{0!r}（是否清除了 portal 名称里的'
                '分号和 # 符号？）'.format(part))
        #
        # Validate coordinates
        #
        if lat is None or lon is None:
            raise PortalParseError(
                lineno, name,
                '缺少 Intel URL 或 "lat,lon" 坐标（是否清除了 portal 名称里的'
                '分号和 # 符号？）')
        if not (-90.0 <= lat <= 90.0):
            raise PortalParseError(
                lineno, name,
                '纬度 {0} 超出 [-90, 90] 范围'.format(lat))
        if not (-180.0 <= lon <= 180.0):
            raise PortalParseError(
                lineno, name,
                '经度 {0} 超出 [-180, 180] 范围'.format(lon))
        if lat == 0.0 and lon == 0.0:
            warnings.append(
                "第 {0} 行（{1}）：坐标是 (0, 0)，请检查 Intel URL。".format(
                    lineno, name))
        #
        # Skip duplicates (portal lists copied from Intel often contain
        # the same portal twice).
        #
        key = (round(lon, 7), round(lat, 7))
        if key in seen:
            warnings.append(
                "第 {0} 行（{1}）：与第 {2} 行（{3}）坐标重复，"
                "已跳过该行。".format(
                    lineno, name, seen[key][0], seen[key][1]))
            continue
        if not name:
            name = 'Portal {0}'.format(lineno)
        seen[key] = (lineno, name)
        portals.append({'name': name, 'lon': lon, 'lat': lat,
                        'keys': keys, 'sbul': sbul,
                        'more_keys': more_keys})
    return portals, warnings


def parse_portal_text(text, portal_list_name='portal list'):
    """Same as parse_portal_lines but takes a whole string."""
    return parse_portal_lines(text.splitlines(), portal_list_name)


def read_portal_file(filename):
    """
    Read a formatted portal file and return a list of portal
    coordinates.

    Inputs:
      filename :: string
        The filename for the portal list

    Returns: portals
      portals :: N-length array of dictionaries
        For each portal:
        'name' the portal name
        'lon' the longitude in degrees
        'lat' the latitude in degrees
        'keys' the number of keys in hand for this portal
        'sbul' True if portal has SBUL
        'more_keys' True if portal is a shared / abundant-key hub
    """
    with open(filename, 'r', encoding='utf-8') as fin:
        portals, warnings = parse_portal_lines(
            fin.readlines(), portal_list_name=filename)
    for warning in warnings:
        print(warning)
    return portals


def maxfield(filename, num_agents=1, num_field_iterations=1000,
             num_cpus=1, max_route_solutions=1000,
             max_route_runtime=60,
             outdir='.', skip_plots=False, skip_step_plots=False,
             res_colors=False, google_api_key=None,
             google_api_secret=None, output_csv=False, verbose=False):
    """
    Given a portal list file, determine the optimal linking and
    fielding strategy to maximize AP, minimize walking distance, and
    minimize the number of keys needed.

    Inputs:
      filename :: string
        The filename containing the properly-formatted portal list.
      num_agents :: integer
        The number of agents in this fielding operation
      num_field_iterations :: integer
        The number of random field plans to generate before choosing
        the best. A larger number of iterations will mean the plan is
        more likely, or closer to, optimal, but it also increases
        runtime.
      num_cpus :: integer
        The number of CPUs used to generate field plans.
        If 1, do not use multiprocessing.
        If < 1, use maximum available CPUs.
        Otherwise, use this many CPUs.
      max_route_solutions :: integer
        The maximum number of agent routing solutions to generate
        before choosing the best. Once max_route_solutions or
        max_route_runtime is reached, the best routing plan is
        selected.
      max_route_runtime :: integer
        The maximum runtime of the agent routing algorithm (seconds).
        Once max_route_solutions or max_route_runtime is reached, the
        best routing plan is selected.
      outdir :: string
        The directory where results are stored. Created if it doesn't
        exist. Default is current directory.
      skip_plots :: boolean
        If True, don't generate any figures
      skip_step_plots :: boolean
        If True, don't generate link-by-link figures
      res_colors :: boolean
        If True, use resistance color scheme, otherwise enlightened
      google_api_key :: string
        If not None, use this as an API key for google maps. If None,
        do not use google maps.
      google_api_secret :: string
        If not None, use this as a signature secret for google maps.
        If None, do not use a google API signature.
      output_csv :: boolean
        If True, also output machine readable CSV files.
      verbose :: boolean
        If True, display helpful information along the way

    Returns: Nothing
    """
    start_time = time.time()
    #
    # Read portal file
    #
    portals = read_portal_file(filename)
    if verbose:
        print("Found {0} portals in portal file: {1}".
              format(len(portals), filename))
        print()
    #
    # Initialize Plan
    #
    plan = Plan(portals, num_agents=num_agents, verbose=verbose)
    #
    # Optimize Plan
    #
    plan.optimize(num_field_iterations=num_field_iterations,
                  num_cpus=num_cpus)
    #
    # Determine agent link assignments
    #
    plan.route_agents(max_route_solutions=max_route_solutions,
                      max_route_runtime=max_route_runtime)
    #
    # Generate plan output files and plots
    #
    results = Results(plan, outdir=outdir, res_colors=res_colors,
                      google_api_key=google_api_key,
                      google_api_secret=google_api_secret,
                      output_csv=output_csv, verbose=verbose)
    results.key_prep()
    results.ownership_prep()
    results.agent_key_prep()
    results.agent_assignments()
    if not skip_plots:
        results.portal_map()
        results.link_map()
        if not skip_step_plots:
            results.step_plots()
    end_time = time.time()
    if verbose:
        print("Total maxfield runtime: {0:.1f} seconds".
              format(end_time-start_time))
