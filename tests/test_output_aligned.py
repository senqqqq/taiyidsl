"""Independent execution rows use local control time and original packed samples."""

import copy

from test_dds_viewer_js import _dds
from test_waveform_gate_viewer_js import _annotated_payload
from test_waveform_pulse_coloring import _node


def test_local_rows_preserve_execution_identity_samples_and_cross_row_zoom():
    payload = _annotated_payload()
    axis = payload["execution_axis"]
    for i in range(8):
        if i:
            point = copy.deepcopy(payload["points"][0])
            point["index"] = i
            payload["points"].append(point)
            timing = copy.deepcopy(axis["points"][0])
            timing["index"] = i
            axis["points"].append(timing)
        payload["points"][i]["coordinates"] = {"depth": i // 4, "sequence_id": i % 4}
    axis.update(shots=20, total_executions=160, scope="global", mode="cyclic")
    data = _node(
        payload,
        r"""
const assert = require('node:assert/strict'), fs = require('node:fs');
const api = require(process.argv[1]);
const axis = require(require('node:path').join(
    require('node:path').dirname(process.argv[1]), 'viewer_execution.js'));
const p = JSON.parse(fs.readFileSync(0,'utf8')), a = p.execution_axis;
const before = JSON.stringify(p);
const select = (point,vary) => axis.alignedExecutions(
    a,p.points,{point,shot:19,vary,projection:'awg'});
(async()=>{
    const {entries} = select(5,'sequence_id');
    assert.deepEqual(entries.map(e=>[e.point,e.shot,e.ordinal]),
                     [[4,19,156],[5,19,157],[6,19,158],[7,19,159]]);
    assert.deepEqual(select(5,'depth').entries.map(e=>e.point),[1,5]);
    assert.equal(select(5,'').nextPoint,6);
    assert.equal(select(7,'').previousPoint,0);
    assert.deepEqual(select(7,'').entries.map(e=>e.point),[6,7]);
    for(const e of entries){
        assert.equal(e.start_s,e.local_start_s);
        assert.equal(e.end_s,e.local_end_s);
        assert.equal(e.offset_s,0);
        assert.deepEqual(e.offset_fraction,['0','1']);
        assert.deepEqual(e.start_fraction,a.points[e.point].awg.start_fraction);
        assert.deepEqual(e.end_fraction,a.points[e.point].awg.end_fraction);
    }
    const window={start_s:'0',duration_s:'0.0000001'};
    const result=await api.replayAligned(p,entries,window,{color_by:'channel'});
    const rows=result.traces.filter(t=>t.meta?.kind==='channel');
    const markers=result.traces.filter(t=>t.meta?.kind==='virtual_z');
    assert.equal(new Set(result.traces.map(t=>t.uid)).size,result.traces.length);
    assert.equal(rows.filter(t=>t.showlegend).length,2);
    assert.deepEqual(markers.map(t=>t.yaxis),['y4','y8','y12','y16']);
    for(const [i,entry] of entries.entries()){
        const direct=await api.replayExecutions(p,[entry],window,{color_by:'channel'});
        for(const ch of [0,1]){
            const trace=rows[2*i+ch];
            assert.equal(trace.yaxis,['y','y5','y9','y13'][i]);
            assert.deepEqual(trace.x,direct.traces[ch].x);
            assert.deepEqual(trace.y,direct.traces[ch].y);
            assert.deepEqual(trace.customdata,direct.traces[ch].customdata);
            assert(trace.x.some(x=>x===0));
        }
    }
    const layout=api.alignedLayout(result.rows,'codes',false,true);
    assert.equal(layout.yaxis8.overlaying,'y5');
    assert.equal(layout.yaxis13.matches,'y');
    assert(layout.yaxis.domain[0]>layout.yaxis5.domain[1]);
    assert.match(layout.annotations[1].text,/P5.*depth = 1.*sequence_id = 1.*shot 19/);
    assert.equal(api.toggleChannel(rows,new Set(),rows[0]).indices.length,4);
    const overview=await api.replayAligned(p,entries,window,{max_samples:4});
    assert(overview.overview && overview.bins>0);
    assert.equal(JSON.stringify(p),before);
    a.mode='sequential';
    assert.deepEqual(select(5,'sequence_id').entries.map(e=>e.ordinal),[99,119,139,159]);
    process.stdout.write(JSON.stringify(entries.length));
})().catch(e=>{console.error(e);process.exit(1)});
""",
    )
    assert data == 4


def test_empty_rows_and_dds_panels_keep_their_own_domains():
    payload = _annotated_payload()
    empty = dict(index=1, coordinates={}, cards=[])
    payload["points"].append(empty)
    payload["points"][0]["dds"] = [_dds()]
    result = _node(
        payload,
        r"""
const fs = require('node:fs'),assert = require('node:assert/strict');
const api=require(process.argv[1]),payload=JSON.parse(fs.readFileSync(0,'utf8'));
(async()=>{
    const entries = [1,0].map(i=>({point:i,shot:0,ordinal:i,offset_s:0}));
    const data=await api.replayAligned(payload,entries,{start_s:0,duration_s:2e-6});
    const layout=api.alignedLayout(data.rows,'voltage',data.hasDDS,true);
    assert(data.hasDDS && data.ddsVertices>0);
    assert.equal(data.rows[0].empty,true);
    assert.match(layout.annotations[0].text,/No output in window/);
    assert(layout.yaxis3.domain[0]>layout.yaxis5.domain[1]);
    assert(layout.yaxis5.domain[0]>layout.yaxis6.domain[1]);
    assert(layout.yaxis6.domain[0]>layout.yaxis7.domain[1]);
    assert.equal(layout.yaxis6.matches,'y2');
    assert.equal(layout.yaxis7.matches,'y3');
    assert(data.traces.some(t=>t.yaxis==='y6' && t.x.length));
    assert(data.traces.some(t=>t.yaxis==='y7' && t.x.length));
    process.stdout.write(JSON.stringify(true));
})().catch(e=>{console.error(e);process.exit(1)});
""",
    )
    assert result
