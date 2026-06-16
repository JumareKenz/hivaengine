# Frontend Guide - Hierarchical Org Units Loading

**Date**: 2026-06-12  
**Feature**: Tree-based org unit selection with lazy loading  
**Status**: ✅ Backend Ready

---

## 🎯 The Issue

Frontend shows: **"Child loading will be implemented with backend support"**

This means the frontend is trying to load org units as a tree (expandable nodes), but the backend endpoint didn't support hierarchical queries.

---

## ✅ Solution: Backend Now Supports Hierarchical Loading

The org units endpoint now supports multiple query modes for tree-based loading:

### Enhanced Endpoint

```http
GET /api/v1/portal/connection/dhis2/{connectionId}/metadata/org-units
```

### New Query Parameters

| Parameter | Type | Description | Example |
|-----------|------|-------------|---------|
| `parent_id` | string | Get children of specific org unit | `?parent_id=MkrYwuQL000` |
| `parent_id=ROOT` | string | Get root-level org units (level 1) | `?parent_id=ROOT` |
| `level` | integer | Get all org units at specific level | `?level=2` |
| `search` | string | Search across all levels | `?search=Akko` |
| `page` | integer | Page number (default: 1) | `?page=2` |
| `page_size` | integer | Items per page (default: 50, max: 200) | `?page_size=100` |

---

## 📊 Enhanced Response Format

```typescript
interface OrgUnitItem {
  id: string;           // DHIS2 UID
  display_name: string; // Human-readable name
  level: number;        // Hierarchy level (1=State, 2=LGA, 3=Ward, 4=Community, 5=Facility)
  parent_id: string | null;  // Parent UID (null for root)
  has_children: boolean;      // Whether this node has children (NEW!)
}

interface OrgUnitsResponse {
  items: OrgUnitItem[];
  total: number;
  page: number;
}
```

---

## 🌳 Example Responses

### 1. Get Root Org Units (Initial Load)

```http
GET /api/v1/portal/connection/dhis2/{id}/metadata/org-units?parent_id=ROOT
```

**Response:**
```json
{
  "items": [
    {
      "id": "MkrYwuQL000",
      "display_name": "go Gombe State",
      "level": 1,
      "parent_id": null,
      "has_children": true
    }
  ],
  "total": 1,
  "page": 1
}
```

### 2. Get Children of Gombe State

```http
GET /api/v1/portal/connection/dhis2/{id}/metadata/org-units?parent_id=MkrYwuQL000
```

**Response:**
```json
{
  "items": [
    {
      "id": "MkrYwuQL001",
      "display_name": "go Akko Local Government Area",
      "level": 2,
      "parent_id": "MkrYwuQL000",
      "has_children": true
    },
    {
      "id": "MkrYwuQL002",
      "display_name": "go Balanga Local Government Area",
      "level": 2,
      "parent_id": "MkrYwuQL000",
      "has_children": true
    }
    // ... 9 more LGAs
  ],
  "total": 11,
  "page": 1
}
```

### 3. Get Children of Akko LGA

```http
GET /api/v1/portal/connection/dhis2/{id}/metadata/org-units?parent_id=MkrYwuQL001
```

**Response:**
```json
{
  "items": [
    {
      "id": "jkrQTuQ0001",
      "display_name": "go Akko Ward",
      "level": 3,
      "parent_id": "MkrYwuQL001",
      "has_children": true
    }
    // ... more wards
  ],
  "total": 10,
  "page": 1
}
```

---

## 💻 Frontend Implementation

### Option 1: Tree Component (Recommended)

Use a tree component library with lazy loading:

```typescript
import { useState } from 'react';

interface TreeNode extends OrgUnitItem {
  children?: TreeNode[];
  isExpanded?: boolean;
  isLoading?: boolean;
}

function OrgUnitTree({ connectionId }: { connectionId: string }) {
  const [rootNodes, setRootNodes] = useState<TreeNode[]>([]);
  const [loading, setLoading] = useState(false);

  // Load root nodes on mount
  useEffect(() => {
    loadRootNodes();
  }, [connectionId]);

  const loadRootNodes = async () => {
    setLoading(true);
    try {
      const response = await dhis2API.getOrgUnits(connectionId, {
        parent_id: 'ROOT',
        page_size: 50
      });
      
      setRootNodes(response.items.map(item => ({
        ...item,
        children: item.has_children ? [] : undefined,
        isExpanded: false
      })));
    } catch (error) {
      console.error('Failed to load root org units:', error);
    } finally {
      setLoading(false);
    }
  };

  const loadChildren = async (node: TreeNode) => {
    if (!node.has_children || node.isLoading) return;
    
    // Update node to show loading state
    updateNodeState(node.id, { isLoading: true });

    try {
      const response = await dhis2API.getOrgUnits(connectionId, {
        parent_id: node.id,
        page_size: 200
      });
      
      const children = response.items.map(item => ({
        ...item,
        children: item.has_children ? [] : undefined,
        isExpanded: false
      }));

      updateNodeState(node.id, {
        children,
        isExpanded: true,
        isLoading: false
      });
    } catch (error) {
      console.error('Failed to load children:', error);
      updateNodeState(node.id, { isLoading: false });
    }
  };

  const updateNodeState = (nodeId: string, updates: Partial<TreeNode>) => {
    const updateNode = (nodes: TreeNode[]): TreeNode[] => {
      return nodes.map(node => {
        if (node.id === nodeId) {
          return { ...node, ...updates };
        }
        if (node.children) {
          return { ...node, children: updateNode(node.children) };
        }
        return node;
      });
    };
    
    setRootNodes(updateNode(rootNodes));
  };

  const toggleNode = async (node: TreeNode) => {
    if (node.isExpanded) {
      // Collapse
      updateNodeState(node.id, { isExpanded: false });
    } else {
      // Expand - load children if not loaded yet
      if (!node.children || node.children.length === 0) {
        await loadChildren(node);
      } else {
        updateNodeState(node.id, { isExpanded: true });
      }
    }
  };

  return (
    <div className="org-unit-tree">
      {loading ? (
        <div>Loading organization units...</div>
      ) : (
        <TreeNodeList nodes={rootNodes} onToggle={toggleNode} />
      )}
    </div>
  );
}

// Recursive tree node renderer
function TreeNodeList({ 
  nodes, 
  onToggle, 
  level = 0 
}: { 
  nodes: TreeNode[]; 
  onToggle: (node: TreeNode) => void;
  level?: number;
}) {
  return (
    <ul style={{ paddingLeft: level * 20 }}>
      {nodes.map(node => (
        <li key={node.id}>
          <div className="tree-node">
            {/* Expand/collapse icon */}
            {node.has_children && (
              <button 
                onClick={() => onToggle(node)}
                className="expand-btn"
              >
                {node.isLoading ? '⏳' : node.isExpanded ? '▼' : '▶'}
              </button>
            )}
            
            {/* Checkbox for selection */}
            <input 
              type="checkbox" 
              value={node.id}
              id={`ou-${node.id}`}
            />
            
            {/* Node label */}
            <label htmlFor={`ou-${node.id}`}>
              {node.display_name}
              <span className="level-badge">Level {node.level}</span>
            </label>
          </div>
          
          {/* Render children if expanded */}
          {node.isExpanded && node.children && node.children.length > 0 && (
            <TreeNodeList 
              nodes={node.children} 
              onToggle={onToggle}
              level={level + 1}
            />
          )}
        </li>
      ))}
    </ul>
  );
}
```

---

### Option 2: Flat List with Level Indentation

If you don't want a full tree, show a flat list with visual hierarchy:

```typescript
function OrgUnitFlatList({ connectionId }: { connectionId: string }) {
  const [orgUnits, setOrgUnits] = useState<OrgUnitItem[]>([]);
  const [selectedLevel, setSelectedLevel] = useState<number>(1);

  useEffect(() => {
    loadOrgUnitsByLevel(selectedLevel);
  }, [connectionId, selectedLevel]);

  const loadOrgUnitsByLevel = async (level: number) => {
    const response = await dhis2API.getOrgUnits(connectionId, {
      level,
      page_size: 200
    });
    setOrgUnits(response.items);
  };

  return (
    <div>
      {/* Level selector */}
      <select 
        value={selectedLevel} 
        onChange={(e) => setSelectedLevel(Number(e.target.value))}
      >
        <option value={1}>State Level</option>
        <option value={2}>LGA Level</option>
        <option value={3}>Ward Level</option>
        <option value={4}>Community Level</option>
        <option value={5}>Facility Level</option>
      </select>

      {/* Org unit list */}
      <select multiple size={10}>
        {orgUnits.map(ou => (
          <option key={ou.id} value={ou.id}>
            {ou.display_name}
          </option>
        ))}
      </select>
    </div>
  );
}
```

---

### Option 3: Search with Lazy Results

Let users search and show matching org units with their hierarchy path:

```typescript
function OrgUnitSearch({ connectionId }: { connectionId: string }) {
  const [searchTerm, setSearchTerm] = useState('');
  const [results, setResults] = useState<OrgUnitItem[]>([]);
  const [searching, setSearching] = useState(false);

  // Debounced search
  useEffect(() => {
    if (!searchTerm || searchTerm.length < 2) {
      setResults([]);
      return;
    }

    const timer = setTimeout(async () => {
      setSearching(true);
      try {
        const response = await dhis2API.getOrgUnits(connectionId, {
          search: searchTerm,
          page_size: 50
        });
        setResults(response.items);
      } catch (error) {
        console.error('Search failed:', error);
      } finally {
        setSearching(false);
      }
    }, 300);

    return () => clearTimeout(timer);
  }, [searchTerm, connectionId]);

  return (
    <div>
      <input
        type="text"
        placeholder="Search org units (e.g., Akko, Gombe, etc.)"
        value={searchTerm}
        onChange={(e) => setSearchTerm(e.target.value)}
      />
      
      {searching && <div>Searching...</div>}
      
      {results.length > 0 && (
        <ul>
          {results.map(ou => (
            <li key={ou.id}>
              <label>
                <input type="checkbox" value={ou.id} />
                {ou.display_name}
                <span className="level-badge">Level {ou.level}</span>
              </label>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
```

---

## 🔧 API Client Update

Add support for new query parameters:

```typescript
// services/dhis2API.ts

interface OrgUnitParams {
  parent_id?: string;  // 'ROOT' for root level, or specific UID
  level?: number;      // 1-5
  search?: string;
  page?: number;
  page_size?: number;
}

export const dhis2API = {
  getOrgUnits: async (
    connectionId: string, 
    params?: OrgUnitParams
  ): Promise<OrgUnitsResponse> => {
    const qs = new URLSearchParams();
    
    if (params?.parent_id) qs.append('parent_id', params.parent_id);
    if (params?.level) qs.append('level', String(params.level));
    if (params?.search) qs.append('search', params.search);
    if (params?.page) qs.append('page', String(params.page));
    if (params?.page_size) qs.append('page_size', String(params.page_size));
    
    const response = await fetch(
      `/api/v1/portal/connection/dhis2/${connectionId}/metadata/org-units?${qs}`,
      { headers: getAuthHeaders() }
    );
    
    if (!response.ok) {
      throw new Error(`Failed to fetch org units: ${response.status}`);
    }
    
    return response.json();
  }
};
```

---

## 📋 Implementation Checklist

- [ ] Update API client with `parent_id` and `level` parameters
- [ ] Update `OrgUnitItem` type to include `parent_id` and `has_children`
- [ ] Choose implementation approach (tree, flat list, or search)
- [ ] Implement initial load (root org units with `parent_id=ROOT`)
- [ ] Implement expand/collapse logic (load children on expand)
- [ ] Add loading states for each node
- [ ] Test with Gombe State hierarchy (1 state → 11 LGAs → 114 wards → 565 communities → 573 facilities)
- [ ] Add search functionality if needed
- [ ] Handle errors gracefully

---

## 🧪 Test Data Available

Your connection has this hierarchy:

```
Level 1 (State): 1 item
└─ Gombe State (MkrYwuQL000)
   
Level 2 (LGA): 11 items
├─ Akko Local Government Area
├─ Balanga Local Government Area
├─ Billiri Local Government Area
└─ ... 8 more

Level 3 (Ward): 114 items
Level 4 (Community): 565 items
Level 5 (Facility): 573 items
```

Total: **1,264 org units** in a 5-level hierarchy

---

## 🐛 Testing Commands

Test the new endpoints in browser console:

```javascript
const token = localStorage.getItem('auth_token');
const connId = '52d9332c-b656-4c64-bc9b-c730ffa7c244';

// Get root org units
fetch(`/api/v1/portal/connection/dhis2/${connId}/metadata/org-units?parent_id=ROOT`, {
  headers: { Authorization: `Bearer ${token}` }
})
.then(r => r.json())
.then(d => {
  console.log('Root org units:', d);
  const rootId = d.items[0].id;
  console.log('Root ID:', rootId);
  
  // Get children of root
  return fetch(`/api/v1/portal/connection/dhis2/${connId}/metadata/org-units?parent_id=${rootId}`, {
    headers: { Authorization: `Bearer ${token}` }
  });
})
.then(r => r.json())
.then(d => console.log('LGAs (children of root):', d));

// Get all level 2 (LGAs)
fetch(`/api/v1/portal/connection/dhis2/${connId}/metadata/org-units?level=2`, {
  headers: { Authorization: `Bearer ${token}` }
})
.then(r => r.json())
.then(d => console.log('All LGAs (level 2):', d));

// Search
fetch(`/api/v1/portal/connection/dhis2/${connId}/metadata/org-units?search=Akko`, {
  headers: { Authorization: `Bearer ${token}` }
})
.then(r => r.json())
.then(d => console.log('Search "Akko":', d));
```

---

## ✅ Expected Results

### Initial Load (Root)
```
✅ 1 org unit returned
✅ Gombe State shown
✅ has_children = true
```

### Expand Gombe State
```
✅ 11 LGAs returned
✅ All have has_children = true
✅ All have parent_id = MkrYwuQL000
```

### Expand Akko LGA
```
✅ ~10 wards returned
✅ All have parent_id = <Akko LGA ID>
✅ All have has_children = true (wards have communities)
```

### Search "Akko"
```
✅ Multiple matches across levels
✅ Akko LGA (level 2)
✅ Akko Ward (level 3)
✅ Akko Community (level 4)
✅ Akko PHCC (level 5)
```

---

## 📞 If Still Not Working

Share:
1. Browser console logs showing API responses
2. Network tab screenshot showing API calls
3. Current frontend code for org unit loading

The backend is **100% ready** for hierarchical loading!
