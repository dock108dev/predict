"""Disposable localhost producers. Parent kills this process; never production access."""
import asyncio,json,sys
from pathlib import Path
from tests.test_e6_transport import IntegrationTests
from app.collection.transport_session import TransportSession

async def main(output,phase):
    import fcntl
    lock=(output.parent/'owner.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    fixture=IntegrationTests();await fixture.asyncSetUp()
    fixture.s.update(reference_enabled=False,duration=120,discovery_cadence=90,stale_seconds=20)
    fixture.s['prediction']['connections']=3
    owner=TransportSession(fixture.s,output,fixture.endpoints);fixture.owner=owner
    # A reconnect is healthy at its snapshot. For the books checkpoint the
    # parent must not kill us until the following Kalshi delta is durable too.
    second_delta = asyncio.Event()
    def acknowledged(row):
        if (row['type'] == 'prediction_book' and row['source'] == 'kalshi'
                and owner.producers['kalshi'].budget.connections == 2
                and row['book']['sync'] == 'synchronized' and row['book']['sequence'] == '2'):
            second_delta.set()
    if phase == 'books':
        owner.acknowledged_observer = acknowledged
    await owner.start()
    folder=Path(output)
    # All URLs come from freshly bound local test servers; no credential loader is used.
    for _ in range(1000):
        if phase=='before_image' and all(p.adapter for p in owner.producers.values()):break
        if (phase in ('books','torn','reconnect','finalization')
                and all(v=='connected' for v in owner.health.values())
                and all(p.budget.connections>=2 for p in owner.producers.values())
                and (phase != 'books' or second_delta.is_set())):
            break
        await asyncio.sleep(.005)
    else:
        raise RuntimeError(f'fixture checkpoint not reached: {phase}, health={owner.health}, '
                           f'second_delta={second_delta.is_set()}')
    if phase=='reconnect':
        for _ in range(1000):
            if owner.health['kalshi']=='connected' and owner.producers['kalshi'].budget.connections>=2:break
            await asyncio.sleep(.005)
        # This fixture models a crash at the interruption request boundary.
        # Freeze synchronously there so a ready old-connection frame cannot race
        # the parent process's kill and turn this into a different scenario.
        producer=owner.producers['kalshi'];original_emit=producer.emit
        def crash_boundary(source,row):
            result=original_emit(source,row)
            if row['type']=='controlled_interruption':owner.intake_closed=True
            return result
        producer.emit=crash_boundary
        await producer.interrupt_connection()
    if phase=='finalization':await owner.stop()
    if phase=='torn':
        # Freeze admission before the simulated crash tail. Otherwise background
        # frames can append a complete line to the torn bytes before the parent
        # kills this process, testing interior corruption instead of a crash tail.
        owner.intake_closed=True
        # Simulate an OS-visible partial append after already fsynced records.
        owner.journal.file.write(b'{"previous":"torn-write');owner.journal.file.flush()
        import os;os.fsync(owner.journal.file.fileno())
    (folder/'ready.json').write_text(json.dumps(dict(pid=__import__('os').getpid(),phase=phase,journal=str(owner.journal.path),session=owner.sid,endpoints=fixture.endpoints)))
    await asyncio.Event().wait()

if __name__=='__main__':asyncio.run(main(Path(sys.argv[1]),sys.argv[2]))
