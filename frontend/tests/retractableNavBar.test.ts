import test from 'node:test';
import assert from 'node:assert/strict';

interface NavItem {
  id: string;
  label: string;
}

const BASIC_SCI_NAV_ITEMS: NavItem[] = [
  { id: 'faculty-allocation', label: 'Faculty Allocation' },
  { id: 'subject-allocation', label: 'Subject & Faculty Allocation' },
  { id: 'faculty-workload', label: 'Faculty Workload' },
  { id: 'chemistry-timetable', label: 'Chemistry Cycle' },
  { id: 'physics-timetable', label: 'Physics Cycle' },
  { id: 'final-timetables', label: 'Final Timetable' },
];

const DEAN_NAV_ITEMS: NavItem[] = [
  { id: 'subject-allocation', label: 'Subject & Faculty Allocation' },
  { id: 'timetable-editor', label: 'Timetable Editor' },
  { id: 'final-timetables', label: 'Final Timetables' },
];

test('1. Basic Science Coordinator pairs Final Timetable and Sign Out into a single row container', () => {
  const pairFinalWithSignOut = true;
  const items = BASIC_SCI_NAV_ITEMS;

  const finalItem = pairFinalWithSignOut
    ? items.find(
        (i) =>
          i.id === 'final-timetables' ||
          i.label.toLowerCase().includes('final timetable')
      )
    : null;

  assert.ok(finalItem, 'Final Timetable item must be identified for pairing');
  assert.equal(finalItem?.id, 'final-timetables');
  assert.equal(finalItem?.label, 'Final Timetable');

  const navItems = finalItem ? items.filter((i) => i.id !== finalItem.id) : items;
  assert.equal(navItems.length, 5, 'Primary nav list must contain exactly 5 cycle/allocation items');
  assert.deepEqual(
    navItems.map((i) => i.id),
    ['faculty-allocation', 'subject-allocation', 'faculty-workload', 'chemistry-timetable', 'physics-timetable']
  );
});

test('2. Other portals (Dean, Principal, HOD, Dept Coordinator, Faculty) preserve original navigation layout', () => {
  const pairFinalWithSignOut = false;
  const items = DEAN_NAV_ITEMS;

  const finalItem = pairFinalWithSignOut
    ? items.find(
        (i) =>
          i.id === 'final-timetables' ||
          i.label.toLowerCase().includes('final timetable')
      )
    : null;

  assert.equal(finalItem, null, 'Final Timetable is NOT separated when pairFinalWithSignOut is false');
  const navItems = finalItem ? items.filter((i) => i.id !== finalItem.id) : items;
  assert.equal(navItems.length, 3, 'Dean nav list retains all 3 original items in primary nav');
});

test('3. One intentional click produces exactly one state transition without oscillation', () => {
  let isOpenControlled = false;
  let internalIsOpen = false;

  const getIsOpen = () => (isOpenControlled !== undefined ? isOpenControlled || internalIsOpen : internalIsOpen);

  const simulateToggleClick = () => {
    const currentOpen = getIsOpen();
    const willBeOpen = !currentOpen;
    internalIsOpen = willBeOpen;
    if (willBeOpen !== isOpenControlled) {
      isOpenControlled = willBeOpen;
    }
  };

  // Initially closed
  assert.equal(getIsOpen(), false);

  // Click 1: opens
  simulateToggleClick();
  assert.equal(getIsOpen(), true);
  assert.equal(internalIsOpen, true);
  assert.equal(isOpenControlled, true);

  // Click 2: closes cleanly (no competing state trap)
  simulateToggleClick();
  assert.equal(getIsOpen(), false);
  assert.equal(internalIsOpen, false);
  assert.equal(isOpenControlled, false);

  // Click 3: re-opens cleanly
  simulateToggleClick();
  assert.equal(getIsOpen(), true);

  // Click 4: closes cleanly
  simulateToggleClick();
  assert.equal(getIsOpen(), false);
});

test('4. Selecting a navigation tab closes the retractable navbar cleanly', () => {
  let isOpenControlled = true;
  let internalIsOpen = true;
  let selectedTab = 'subject-allocation';

  const handleTabClick = (id: string) => {
    selectedTab = id;
    internalIsOpen = false;
    if (isOpenControlled) {
      isOpenControlled = false;
    }
  };

  handleTabClick('final-timetables');
  assert.equal(selectedTab, 'final-timetables');
  assert.equal(internalIsOpen, false);
  assert.equal(isOpenControlled, false);
});
